"""Copy upstream license and copyright notices available in the build environment."""
import json
import re
import sys
import shutil
from importlib.metadata import distribution, PackageNotFoundError
from pathlib import Path

target=Path(sys.argv[1])/'ThirdParty'
target.mkdir(exist_ok=True)
root=Path(sys.prefix)
meta=root/'conda-meta'
packages='aiohttp aiohappyeyeballs aiosignal attrs cffi cryptography frozenlist idna multidict pillow propcache pycparser pyinstaller pywin32 yarl bcrypt typing_extensions'.split()
versions=[]
for name in packages:
    try:
        dist=distribution(name)
    except PackageNotFoundError:
        continue
    versions.append(f'{name} {dist.version}')
    for f in dist.files or []:
        if re.match(r'(?i)^(copying|licen[cs]e|notice|copyright)', f.name):
            path=Path(dist.locate_file(f))
            if path.is_file():
                shutil.copyfile(path,target/(name+'-'+path.name))
if (root/'LICENSE.txt').exists():
    shutil.copyfile(root/'LICENSE.txt',target/'Python-license.txt')
for name in packages+'python tk openssl tcl libffi libwebp libwebp-base libtiff libjpeg-turbo jpeg lcms2 lerc bzip2 expat xz libdeflate openjpeg sqlite zlib zstd libmpdec libexpat'.split():
    for record in meta.glob(name+'-*.json'):
        info=json.loads(record.read_text(encoding="utf-8"))
        if info.get('name')!=name:
            continue
        base=root/'pkgs'/record.stem/'info'/'licenses'
        for i,path in enumerate(base.rglob('*')):
            if path.is_file():
                shutil.copyfile(path,target/(name+'-'+str(i)+'-'+path.name))
(target/'versions.txt').write_text('\n'.join(versions)+'\n',encoding='utf-8')
