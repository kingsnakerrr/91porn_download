#!/usr/bin/env python3
"""Host-side registration of dedicated media directories on mounted data disks."""
import hashlib, json, os, re, subprocess
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
REGISTRY = PROJECT / 'storage-mounts.json'
OVERRIDE = PROJECT / 'compose.override.yaml'

def safe_mount(p):
    return p != Path('/') and any(p == Path(b) or p.is_relative_to(Path(b)) for b in ('/data','/mnt','/media','/srv'))

def setup():
    env = dict(line.rstrip('\n').split('=',1) for line in (PROJECT/'.env').read_text().splitlines() if '=' in line and not line.lstrip().startswith('#'))
    original = (PROJECT / env.get('MEDIA_DIR','./media')).resolve()
    original.mkdir(parents=True, exist_ok=True)
    raw = subprocess.check_output(['findmnt','--json','--list','--output','TARGET,FSTYPE'], text=True)
    types = {'ext2','ext3','ext4','xfs','btrfs','zfs','f2fs','ntfs','ntfs3','exfat','vfat','nfs','nfs4','cifs'}
    mounts = {Path(x['target']) for x in json.loads(raw)['filesystems'] if x['fstype'] in types and safe_mount(Path(x['target']))}
    extra = os.environ.get('REMI_EXTRA_MOUNTS','')
    for target in filter(None,extra.split(':')):
        p = Path(target)
        if not safe_mount(p) or not p.is_absolute() or p.resolve()!=p or not os.path.ismount(p):
            raise SystemExit(f'Not an approved mounted data disk: {p}')
        mounts.add(p)
    registry = json.loads(REGISTRY.read_text()) if REGISTRY.exists() else {}
    for key, target in registry.items():
        if not re.fullmatch(r'/storage/disk-[0-9a-f]{16}',key): raise SystemExit('Invalid storage registry')
        p = Path(target)
        if not safe_mount(p.parent) or p.name!='remi-media' or p.resolve()!=p or not p.is_dir() or not os.path.ismount(p.parent):
            raise SystemExit(f'Existing data disk unavailable: {p}; mount it before upgrading.')
    for mount in sorted(mounts):
        if mount.resolve()!=mount: continue
        p=mount/'remi-media'
        if p.is_symlink() or p.resolve()!=p: raise SystemExit(f'Unsafe media directory: {p}')
        if p==original or p.is_relative_to(original) or original.is_relative_to(p): continue
        if PROJECT==p or PROJECT.is_relative_to(p) or p.is_relative_to(PROJECT): continue
        p.mkdir(mode=0o750,exist_ok=True)
        key='/storage/disk-'+hashlib.sha256(str(p).encode()).hexdigest()[:16]
        registry[key]=str(p)
    volumes=[{'type':'bind','source':v,'target':k,'bind':{'create_host_path':False}} for k,v in sorted(registry.items())]
    override={'services':{'remi-media':{'environment':{'EXTRA_MEDIA_ROOTS':json.dumps(registry,ensure_ascii=False)},'volumes':volumes}}}
    for path, value in [(REGISTRY,registry),(OVERRIDE,override)]:
        tmp=path.with_suffix(path.suffix+'.tmp'); tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n'); tmp.chmod(0o600); tmp.replace(path)
    print('Existing media root:',original)
    for k,v in registry.items(): print('Data disk:',v,'->',k)

if __name__=='__main__': setup()
