"""One-time, create-only local preparation of the approved room reply counts."""
from datetime import datetime
from zoneinfo import ZoneInfo
import json,os,secrets,stat,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from luo import room_context as rc, group_memory, liveconfig
from luo.autowire import _unique
from platforms import native
from prepare_group_memory import on_disk, publish_file

HOME=Path.home()/'Library/Application Support/ALuo/data-live'


def require(value):
    if not value:
        raise ValueError('源文件检查未通过')


def compile_shapes(directory,bot,rooms):
    require(len(rooms)==len(set(rooms))==3 and not directory.is_symlink())
    salt=secrets.token_hex(16)
    result=dict(v=1,salt=salt,rooms={})
    for room in rooms:
        require(room.isascii() and room.isdigit())
        path=directory/(room+'.json')
        s=path.lstat()
        require(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and 0<s.st_size<=1024*1024
                and on_disk(s))
        with os.fdopen(native.open_file(path), 'rb') as stream:
            doc=json.loads(stream.read(1024*1024+1),object_pairs_hook=_unique)
        shapes=doc['reply_shapes']
        counts=shapes['counts']
        require(doc['group_id']==room and shapes['schema_version']==1 and isinstance(counts,dict)
                and all(k in rc.SHAPES and type(n) is int and 0<=n<=100000 for k,n in counts.items())
                and sum(counts.values())==shapes['total']>0)
        stamp=int(datetime.strptime(doc['build_date'],'%Y-%m-%d').replace(tzinfo=ZoneInfo('Asia/Shanghai')).timestamp())
        result['rooms'][group_memory.key(salt,bot,room)]=dict(ts=stamp,counts=counts)
    return result


def publish(home,data):
    publish_file(home / rc.NAME, json.dumps(data, separators=(',',':')).encode())


def main():
    # The folder with one <group>.json of reply counts for every group.
    require(len(sys.argv) in (2,3) and sys.argv[2:] in ([],['--apply']))
    state,plan=liveconfig.history_binding(HOME)
    require(state=='ready' and plan)
    data=compile_shapes(Path(sys.argv[1]).resolve(),plan['bot'],plan['rooms'])
    require(liveconfig.exists_unchanged(HOME,plan))
    if sys.argv[2:]:
        publish(HOME,data)
    print(json.dumps(dict(saved=bool(sys.argv[2:]),groups=len(data['rooms']),
        samples=sum(sum(x['counts'].values()) for x in data['rooms'].values()))))


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        sys.exit('准备失败，未覆盖任何文件。'+type(exc).__name__)
