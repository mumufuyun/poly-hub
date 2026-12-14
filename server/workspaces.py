"""Poly Hub workspace selection and private, non-linked task copies."""
from pathlib import Path
import hashlib
import os
import shutil
import stat
import tempfile

# Keep local configuration and agent state out of new assistant workspaces.
SKIP={'.git','.hg','.svn','.agent-context','.codex','.gemini','.ssh','.config','.aws',
      'node_modules','.venv','venv','__pycache__','.cache','.DS_Store','.npmrc','.netrc',
      'credentials.json','id_rsa','id_ed25519','target','.next','.idea','.vscode'}
LIMIT=128*1024**2
COUNT=4000


def scan(root, copy_to=None):
    """Hash regular files without following symlinks, including during traversal."""
    total=count=0
    records={}
    def walk(fd,rel):
        nonlocal total,count
        for name in sorted(os.listdir(fd)):
            if name.startswith('.') or name.lower() in SKIP or name.lower().endswith(('.pem','.key','.p12','.pfx','.sqlite3','.keystore','.kdbx')):continue
            item=rel/name
            count+=1
            if count>COUNT or len(item.parts)>60:raise ValueError("目录文件过多，请使用空白工作区或较小的项目")
            meta=os.stat(name,dir_fd=fd,follow_symlinks=False)
            dest=copy_to/item if copy_to else None
            if stat.S_ISDIR(meta.st_mode):
                child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                try:
                    if dest:dest.mkdir(mode=0o700)
                    walk(child,item)
                finally:os.close(child)
            elif stat.S_ISREG(meta.st_mode):
                file=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
                with os.fdopen(file,'rb') as stream:
                    if not stat.S_ISREG(os.fstat(file).st_mode):raise ValueError('项目文件已变化，请重试')
                    sha=hashlib.sha256()
                    out=dest.open('xb') if dest else None
                    try:
                        while True:
                            buf=stream.read(131072)
                            if not buf:break
                            total+=len(buf)
                            if total>LIMIT:raise ValueError("项目超过 128 MB，请使用空白工作区或较小的项目")
                            sha.update(buf)
                            if out:out.write(buf)
                    finally:
                        if out:out.close()
                    if dest:dest.chmod(0o700 if meta.st_mode&0o100 else 0o600)
                    records[str(item)]=sha.hexdigest()
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:walk(fd,Path())
    finally:os.close(fd)
    return records


def prepare(base, origin, mode, count):
    if mode in ('shared','copy') and (not origin or not Path(origin).is_absolute()):raise ValueError('原工作目录不可用')
    if mode=='shared':
        if not origin or not Path(origin).is_dir():raise ValueError('原工作目录不可用')
        return None,[origin]*count,{}
    if mode not in ('empty','copy'):raise ValueError('请选择工作区')
    parent=Path(base).resolve()/'workspaces'
    parent.mkdir(exist_ok=True,mode=0o700)
    if parent.is_symlink():raise ValueError('工作区目录异常')
    group=Path(tempfile.mkdtemp(dir=parent,prefix='poly-'))
    try:
        places=[group/str(i+1) for i in range(count)]
        places[0].mkdir(mode=0o700)
        records={}
        if mode=='copy':
            source=Path(origin).resolve()
            if not origin or source==Path.home() or source in parent.parents or source==parent or len(source.parts)<3:
                raise ValueError('请使用具体项目目录，或选空白工作区')
            records=scan(source,places[0])
        for dest in places[1:]:shutil.copytree(places[0],dest,symlinks=True)
        return group,list(map(str,places)),records
    except BaseException:
        shutil.rmtree(group,ignore_errors=True)
        raise


def changes(original, baseline, branches):
    """Compare component edits and changes since launch. Never write to the source."""
    warnings=[]
    edits={}
    try:
        live=scan(Path(original)) if original else {}
    except (ValueError,OSError):
        live=None
        warnings.append('无法核对原目录，请人工检查')
    for key,folder in branches:
        try:current=scan(Path(folder))
        except (ValueError,OSError):
            warnings.append('部分工作区无法完整比较')
            continue
        for path in baseline.keys()|current.keys():
            if baseline.get(path)!=current.get(path):
                edits.setdefault(path,{})[key]=current.get(path)
    rows=[]
    for path,versions in sorted(edits.items()):
        overlap=len(versions)>1
        outside=live is not None and live.get(path)!=baseline.get(path)
        rows.append(dict(path=path,parts=list(versions),overlap=overlap,source_changed=outside,
                         conflict=bool(outside or len(set(versions.values()))>1)))
    rows.sort(key=lambda x:(not x['conflict'],not x['overlap']))
    return dict(files=rows[:150],total=len(rows),conflicts=sum(r['conflict'] for r in rows),warnings=warnings)
