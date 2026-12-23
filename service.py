"""HTTPS service for a trusted office network. One listener, one catalog."""
import asyncio
import base64
import contextlib
import datetime as dt
import ipaddress
import json
import sqlite3
import ssl
import threading
from pathlib import Path

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from common import APPID, CHUNK, LEGACY_CHUNK, Problem, VERSION, check
from storage import Catalog


def certificates(cfg):
    cfg = Path(cfg)
    cfg.mkdir(parents=True,exist_ok=True)
    file = cfg / "service.pem"
    if not file.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        cn = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "DataCabinet Local")])
        now = dt.datetime.now(dt.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(cn).issuer_name(cn)
                .serial_number(x509.random_serial_number()).public_key(key.public_key())
                .not_valid_before(now-dt.timedelta(days=1)).not_valid_after(now+dt.timedelta(days=1825))
                .add_extension(x509.BasicConstraints(ca=False,path_length=None),critical=True)
                .sign(key,hashes.SHA256()))
        with open(file,"xb") as f:
            f.write(cert.public_bytes(serialization.Encoding.PEM))
            f.write(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    cert = x509.load_pem_x509_certificate(file.read_bytes())
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(file))
    return context, cert.fingerprint(hashes.SHA256()).hex()


class Service:
    def __init__(self, base, config, address, port, log=print):
        self.base, self.config, self.address, self.port = base,config,address,port
        self.log = log
        self.ready = threading.Event()
        self.error = None

    def start(self):
        def run():
            try:
                asyncio.run(self.serve())
            except Exception as e:
                self.error = e
                self.ready.set()
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        self.ready.wait(20)
        if self.error:
            raise self.error
        check(self.ready.is_set(), "服务启动超时")
        return self

    def stop(self):
        if self.thread.is_alive():
            self.loop.call_soon_threadsafe(self.exit.set)
            self.thread.join(30)

    async def serve(self):
        self.loop = asyncio.get_running_loop()
        self.exit = asyncio.Event()
        self.slots = asyncio.Semaphore(12)
        self.catalog = Catalog(self.base, self.config)
        self.maintenance = asyncio.create_task(self.maintain_storage())
        ctx,self.fingerprint = certificates(self.config)
        app = web.Application(client_max_size=CHUNK+1, handler_args={'max_field_size':16384,
                                                                      'auto_decompress':False})
        app.router.add_post('/v1/{op}',self.handle)
        runner = web.AppRunner(app,access_log=None,shutdown_timeout=10)
        await runner.setup()
        try:
            site = web.TCPSite(runner,self.address,self.port,ssl_context=ctx)
            await site.start()
            self.port = runner.addresses[0][1]
            self.ready.set()
            await self.exit.wait()
        finally:
            self.maintenance.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.maintenance
            await runner.cleanup()

    async def maintain_storage(self):
        """Keep the server-trash retention policy effective without requiring a restart."""
        while True:
            await asyncio.to_thread(self.catalog.cleanup_deleted)
            try:
                await asyncio.wait_for(self.exit.wait(), timeout=6 * 60 * 60)
            except asyncio.TimeoutError:
                continue

    async def handle(self, request):
        try:
            peer = ipaddress.ip_address(request.remote)
            if not (peer.is_private or peer.is_loopback):
                raise web.HTTPForbidden()
            check('Origin' not in request.headers and request.headers.get('X-Data-App') == APPID,
                  "客户端版本不兼容")
            check(not request.headers.get('Content-Encoding'), "不支持传输压缩")
            op = request.match_info['op']
            if op == 'info':
                return web.json_response({"app":APPID,"version":VERSION,"chunk":CHUNK})
            token = request.headers.get('X-Device','')
            async with self.slots:
                body = await asyncio.wait_for(request.read(),90)
                if op == 'push':
                    args = json.loads(base64.b64decode(request.headers["X-Part"],validate=True))
                else:
                    check(len(body) <= 65536,"参数过长")
                    args,body=json.loads(body),b''
                check(isinstance(args,dict), "参数格式错误")
                requested = request.headers.get('X-Data-Chunk')
                if requested is None:
                    requested = LEGACY_CHUNK
                else:
                    requested = int(requested)
                check(LEGACY_CHUNK <= requested <= CHUNK, "客户端分块配置无效")
                args['chunk'] = requested
                result = await asyncio.to_thread(self.catalog.request,token,op,args,body)
            if op in ('start','finish','publish','discard','delete'):
                self.log(f"{peer}   "+dict(start='创建上传',finish='校验完成',publish='更新发布状态',
                                           discard='取消任务',delete='删除数据集')[op])
            if isinstance(result,bytes):
                return web.Response(body=result,content_type='application/octet-stream')
            return web.json_response(result)
        except web.HTTPException:
            raise
        except Problem as e:
            return web.json_response({"error":str(e)}, status=400)
        except sqlite3.IntegrityError:
            return web.json_response({"error":"同名文件或数据集已存在，请更改名称"},status=409)
        except (ValueError,TypeError,KeyError,OverflowError,AttributeError):
            return web.json_response({"error":"无效的数据请求"}, status=400)
        except Exception as e:
            self.log(f"存储或网络错误  {type(e).__name__}  {e}")
            return web.json_response({"error":"服务端未能完成操作，请检查磁盘和服务日志"},status=500)
