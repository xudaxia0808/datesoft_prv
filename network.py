import base64
import hashlib
import hmac
import http.client
import json
import os
import secrets
import ssl
import threading
from pathlib import Path

from common import APPID, CHUNK, LEGACY_CHUNK, Problem, check

class NetworkFailure(Problem):
    pass


def device_secret(folder):
    """No human password. Protect a random per-service capability with user-scoped DPAPI."""
    import win32crypt
    path = Path(folder) / "identity.dat"
    path.parent.mkdir(parents=True,exist_ok=True)
    if not path.exists():
        data = win32crypt.CryptProtectData(secrets.token_bytes(32),"DataCabinet",None,None,None,1)
        with path.open('xb') as f:
            f.write(data)
    return win32crypt.CryptUnprotectData(path.read_bytes(),None,None,None,1)[1].hex()


class Connections(threading.local):
    class Holder:
        def __init__(self):
            self.connection = None

        def __del__(self):
            if self.connection:
                self.connection.close()

    def __init__(self):
        self.holder = self.Holder()

    @property
    def conn(self):
        return self.holder.connection

    @conn.setter
    def conn(self, value):
        self.holder.connection = value


class API:
    def __init__(self,host,port,pin='',token=''):
        self.host,self.port,self.pin,self.token = host.strip(),int(port),pin,token
        self.chunk = LEGACY_CHUNK
        check(self.host and not any(c in self.host for c in "/\\:@?# \r\n\t") and 0<self.port<=65535,
              "请检查服务器地址与端口")
        self.pool = Connections()
        # This is a private PKI with an exact server certificate pin, independent of DHCP.
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.ctx.minimum_version=ssl.TLSVersion.TLSv1_2

    def connect(self,op):
        c = http.client.HTTPSConnection(self.host,self.port,timeout=6,context=self.ctx)
        c.connect()
        fp = hashlib.sha256(c.sock.getpeercert(binary_form=True)).hexdigest()
        if self.pin:
            if not hmac.compare_digest(self.pin,fp):
                c.close()
                raise Problem("服务器身份已变化，已停止发送数据。请核对服务端指纹。")
        elif op == "info":
            self.pin = fp
        else:
            c.close()
            raise Problem("请先测试服务器连接")
        c.sock.settimeout(10 if op=='info' else 300)
        self.pool.conn = c
        return c

    def call(self,op,blob=None,**args):
        check(op == "info" or (self.token and self.pin), "请先连接并设置个人标识")
        headers={"X-Data-App":APPID,"X-Data-Chunk":str(self.chunk)}
        if op != 'info':
            headers["X-Device"] = self.token
        payload=json.dumps(args,ensure_ascii=False,separators=(',',':')).encode('utf-8')
        if blob is not None:
            headers['X-Part']=base64.b64encode(payload).decode('ascii')
            payload=blob
        conn=getattr(self.pool,'conn',None)
        try:
            if conn is None or conn.sock is None:
                conn=self.connect(op)
            # Do not let http.client silently open an unpinned socket.
            conn.auto_open=False
            conn.request('POST','/v1/'+op,body=payload,headers=headers)
            res=conn.getresponse()
            raw=res.read(64*1024**2)
            if res.status != 200:
                try:
                    error=json.loads(raw)['error']
                except (KeyError,ValueError,TypeError):
                    error=f"请求失败（{res.status}）"
                raise Problem(error)
            if op == 'read':
                check(len(raw)<=CHUNK,"分块过大")
                return raw
            data=json.loads(raw)
            if op=='info':
                check(data.get('app')==APPID, "请确认服务器程序及版本")
                chunk=data.get('chunk',LEGACY_CHUNK)
                check(type(chunk) is int and LEGACY_CHUNK <= chunk <= CHUNK,
                      "服务器分块配置无效")
                self.chunk=chunk
            return data
        except (OSError,http.client.HTTPException,ValueError) as e:
            if conn:
                conn.close()
            self.pool.conn=None
            raise NetworkFailure("连接中断，请检查办公 Wi-Fi、服务端和地址") from e

    def close(self):
        if getattr(self.pool,"conn",None):
            self.pool.conn.close()
