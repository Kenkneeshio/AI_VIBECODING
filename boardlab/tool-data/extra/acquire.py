"""Cache vendor deliveries without installing software or submitting registration forms."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import requests, hashlib, os, json, datetime, zipfile, tarfile, sys
root=Path(__file__).resolve().parent.parent
urls = [
("extra","GNU-Electric","electric-9.08.1.jar","https://ftp.gnu.org/gnu/electric/electric-9.08.1.jar","source and binary distribution"),
("extra","Xyce","Xyce.zip","https://codeload.github.com/Xyce/Xyce/zip/HEAD","source snapshot"),
("extra","pcb-rnd","pcb-rnd_3.1.10.orig.tar.bz2","https://deb.debian.org/debian/pool/main/p/pcb-rnd/pcb-rnd_3.1.10.orig.tar.bz2","upstream source via Debian archive"),
("extra","atlc","atlc_4.6.1.orig.tar.bz2","https://deb.debian.org/debian/pool/main/a/atlc/atlc_4.6.1.orig.tar.bz2","upstream source via Debian archive"),
("vendor","ltspice","LTspice64.msi","https://ltspice.analog.com/software/LTspice64.msi","Windows x64 installer"),
("vendor","ltpowercad-planner","LTpowerCADII.zip","https://ltpowercad.analog.com/software/LTpowerCADII.zip","Windows installer"),
("vendor","ltpowerplay","setupltpowerplay.exe","https://ltpowerplay.analog.com/downloads/first_time_installer/setupltpowerplay.exe","Windows installer"),
("vendor","adisimrf","setup.exe","https://adisimrf.download.analog.com/ADISimRF/setup.exe","ClickOnce bootstrapper"),
("vendor","adisimpll","adisimpll-v5-90-03-setup.zip","https://www.analog.com/media/en/engineering-tools/design-tools/adisimpll-v5-90-03-setup.zip","Windows installer"),
("vendor","adisimclk","ADIsimCLK_setup.zip","https://www.analog.com/media/en/engineering-tools/design-tools/ADIsimCLK_setup.zip","Windows installer"),
("vendor","simplis","Elements-setup.exe","https://djiwkrplv14xj.cloudfront.net/Elements-setup.exe","SIMetrix/SIMPLIS Elements installer"),
("vendor","polar","Si9000e_2023_v23_09_21.zip","https://www.polarinstruments.com/Si9000/2309/Si9000e_2023_v23_09_21.zip","versioned evaluation installer"),
]
def fetch(rec):
    family,tool,name,url,kind=rec
    folder=root/family/tool; folder.mkdir(parents=True,exist_ok=True)
    dest=folder/name; meta=dest.with_suffix(dest.suffix+'.json'); tmp=dest.with_suffix(dest.suffix+'.part')
    if dest.is_file() and meta.is_file(): return
    row=dict(project=tool,artifact=name,url=url,kind=kind,attempt_utc=datetime.datetime.now(datetime.timezone.utc).isoformat())
    try:
        with requests.get(url,stream=True, timeout=(12,30),headers={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"}) as r:
            r.raise_for_status()
            if 'text/html' in r.headers.get('Content-Type','').lower(): raise ValueError('Endpoint returned a web page at '+r.url)
            d=hashlib.sha256()
            with tmp.open('wb') as f:
                for block in r.iter_content(1024*1024):
                    d.update(block); f.write(block)
            row.update(resolved_url=r.url)
        if name.endswith(('.zip','.jar')):
            with zipfile.ZipFile(tmp) as z:
                row.update(members=len(z.infolist()),sample_paths=z.namelist()[:16],comment=z.comment[:100].decode(errors='replace'))
        elif name.endswith('.bz2'):
            with tarfile.open(tmp) as t: row.update(members=len(t.getmembers()),sample_paths=t.getnames()[:16])
        else:
            with tmp.open('rb') as f: magic=f.read(8)
            if name.endswith('.pdf') and not magic.startswith(b'%PDF'):raise ValueError('Expected PDF header')
            if name.endswith('.msi') and magic!=bytes.fromhex('d0cf11e0a1b11ae1'): raise ValueError('Expected MSI container')
            if name.endswith('.exe') and not magic.startswith(b'MZ'): raise ValueError('Expected PE')
        row.update(status='downloaded',sha256=d.hexdigest(),bytes=tmp.stat().st_size)
        os.replace(tmp,dest)
    except Exception as exc:
        row.update(status='download failed',error=str(exc))
        tmp.unlink(missing_ok=True)
    meta.write_text(json.dumps(row,indent=2),encoding='utf-8');print(tool,row['status'],row.get('bytes',row.get('error')),flush=True)
if __name__=='__main__':
    with ThreadPoolExecutor(10) as pool:list(pool.map(fetch,urls))

