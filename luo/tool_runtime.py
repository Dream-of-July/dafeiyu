"""A bounded interpreter for pure, locally authored text tools.

Source becomes data for a closed set of AST visitors, never a Python code
object. The host passes only source and test inputs to a fresh worker.
"""
import ast
from contextlib import contextmanager
import json
import math
import operator
import os
import re
import subprocess
import sys

# This file also runs alone under -I -S. The worker must set OS limits before
# reading any input, without importing the application or extending sys.path.
_JOB_OBJECT = sys.platform == 'win32'
_DARWIN_LIMITS = sys.platform == 'darwin'
if not _JOB_OBJECT:
    import resource

GUIDE = (
    '只写一个 Python 子集函数 def solve(text):，输入和返回值都是最多 1024 字的字符串。'
    '源码最多 4000 字。支持局部赋值、if、for、while、break、continue、切片、算术和比较。'
    '可用 str、int、float、bool、len、range、list、sum、min、max、abs、round、sorted、'
    '字符串的 strip/split/join/replace/lower/upper/startswith/endswith/count/find/isdigit 等方法，'
    '扁平列表的 append/pop/reverse/sort 等方法。只用位置参数。'
    '禁止导入、递归、推导式、字典、任意属性访问、格式模板、读写文件、网络和动态执行。'
)

class RuntimeFault(ValueError):
    """Sanitized user-facing error. Never include source, input or a Python traceback."""


_LIMIT='工具资源超限'
_BAD='工具格式不正确'
_RULE='不支持的工具语法'
_TYPE='参数或类型不匹配'
_RESULT='工具须返回字符串'
_TIMEOUT='工具运行超时'
_FAILED='工具执行失败'
_LENGTH='工具输出过长'
_ERRORS=(_LIMIT,_BAD,_RULE,_TYPE,_RESULT,_TIMEOUT,_FAILED,_LENGTH,'工具输入过长','源码过长','测试用例无效','工具语法错误','计算或索引错误','变量未定义')
_STR_METHODS=frozenset('strip lstrip rstrip split rsplit splitlines join replace lower upper casefold capitalize title swapcase startswith endswith find rfind index rindex count isalpha isdigit isalnum isspace islower isupper isdecimal isnumeric isascii istitle removesuffix removeprefix'.split())
_LIST_METHODS=frozenset('append pop count index reverse sort remove clear copy'.split())
_BUILTINS={'len':len,'str':str,'int':int,'float':float,'bool':bool,'abs':abs,'round':round,
           'sum':sum,'min':min,'max':max,'sorted':sorted,'list':list,'range':range}
_BIN={ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,ast.Div:operator.truediv,
      ast.FloorDiv:operator.floordiv,ast.Mod:operator.mod,ast.Pow:operator.pow}
_CMP={ast.Eq:operator.eq,ast.NotEq:operator.ne,ast.Lt:operator.lt,ast.LtE:operator.le,
      ast.Gt:operator.gt,ast.GtE:operator.ge,ast.In:lambda a,b:a in b,ast.NotIn:lambda a,b:a not in b}
_UNARY={ast.Not:operator.not_,ast.UAdd:operator.pos,ast.USub:operator.neg}
_ALLOWED={ast.FunctionDef,ast.arguments,ast.arg,ast.Name,ast.Load,ast.Store,ast.Constant,
          ast.List,ast.Tuple,ast.Subscript,ast.Slice,ast.Call,ast.Attribute,ast.IfExp,ast.Compare,
          ast.UnaryOp,ast.BinOp,ast.BoolOp,ast.And,ast.Or,ast.Assign,ast.AugAssign,ast.Expr,
          ast.If,ast.For,ast.While,ast.Return,ast.Break,ast.Continue,ast.Pass,*_BIN,*_CMP,*_UNARY}
_SCALARS=(str,int,float,bool,type(None))
_SEQS=(str,list,tuple)
_NUM=(int,float,bool)


def _require(ok,message=_RULE):
    if not ok:
        raise RuntimeFault(message)


def _valid_text(value,maximum):
    return type(value) is str and len(value)<=maximum and not re.search('[\ud800-\udfff]',value)


def _program(source):
    try:
        tree=ast.parse(source)
    except (SyntaxError,ValueError):
        raise RuntimeFault('工具语法错误') from None
    _require(len(tree.body)==1 and type(tree.body[0]) is ast.FunctionDef,_BAD)
    fn=tree.body[0]
    a=fn.args
    _require(fn.name=='solve' and not fn.decorator_list and fn.returns is None and
             not getattr(fn,'type_params',None) and not a.posonlyargs and not a.defaults and
             not a.kwonlyargs and a.kwarg is None and a.vararg is None and
             len(a.args)==1 and a.args[0].arg=='text' and a.args[0].annotation is None,_BAD)
    todo=[(fn,None,0)]
    count=0
    names=set()
    while todo:
        n,parent,depth=todo.pop()
        count+=1
        _require(count<=650 and depth<=40,_LIMIT)
        _require(type(n) in _ALLOWED and (type(n) is not ast.FunctionDef or n is fn))
        if isinstance(n,ast.Name):
            _require(len(n.id)<=48 and not n.id.startswith('__'))
            if isinstance(n.ctx,ast.Store):
                _require(n.id not in _BUILTINS and n.id!='solve')
                names.add(n.id)
                _require(len(names)<=64,_LIMIT)
        elif isinstance(n,ast.Attribute):
            _require(isinstance(parent,ast.Call) and parent.func is n and n.attr in _STR_METHODS|_LIST_METHODS)
        elif isinstance(n,ast.Call):
            _require(not n.keywords and len(n.args)<=16 and (isinstance(n.func,ast.Attribute)
                     or (isinstance(n.func,ast.Name) and n.func.id in _BUILTINS)))
        elif isinstance(n,ast.Assign):
            _require(len(n.targets)==1)
        elif isinstance(n,ast.AugAssign):
            _require(isinstance(n.target,ast.Name))
        elif isinstance(n,(ast.Break,ast.Continue)):
            _require(parent is not fn)
        elif isinstance(n,ast.Constant):
            _require(type(n.value) in _SCALARS)
        todo.extend((child,n,depth+1) for child in ast.iter_child_nodes(n))
    return fn.body


class _Return(Exception):
    pass

class _Break(Exception):
    pass

class _Continue(Exception):
    pass


def _size(x):
    t=type(x)
    _require(t in _SCALARS,_TYPE)
    if t is str:
        _require(_valid_text(x,4096),_LIMIT)
        return len(x)+1
    if t is int:
        _require(x.bit_length()<=128,_LIMIT)
    if t is float:
        _require(math.isfinite(x),_LIMIT)
    return 1


class _Machine:
    def __init__(self,text):
        self.env={'text':text}
        self.ticks=50000
        self.space=2000000
        self.next_sample=50000
        self.weights={}

    def charge(self,n=1):
        self.ticks-=n
        _require(self.ticks>=0,_LIMIT)
        if self.ticks<=self.next_sample:
            _rss()
            self.next_sample=self.ticks-128

    def value(self,x):
        if type(x) in (list,tuple):
            _require(len(x)<=1024,_LIMIT)
            size=sum(_size(v) for v in x)
            _require(size<=8192,_LIMIT)
            if type(x) is list:
                self.weights[id(x)]=size
        else:
            size=_size(x)
        self.space-=size
        _require(self.space>=0,_LIMIT)
        return x

    def binary(self,op,x,y):
        if op is ast.Add and type(x) in _SEQS:
            _require(type(y) is type(x),_TYPE)
            _require(len(x)+len(y)<=(4096 if type(x) is str else 1024),_LIMIT)
        elif op is ast.Mult and (type(x) in _SEQS or type(y) in _SEQS):
            a,b=(x,y) if type(x) in _SEQS else (y,x)
            _require(type(b) is int,_TYPE)
            _require(abs(b)<=4096 and len(a)*b<=(4096 if type(a) is str else 1024),_LIMIT)
        else:
            # In particular, never invoke string formatting via percent.
            _require(type(x) in _NUM and type(y) in _NUM,_TYPE)
            if op is ast.Pow:
                _require(type(x) is int and type(y) is int and 0<=y<=64,_LIMIT)
        return self.value(_BIN[op](x,y))

    def call(self,n):
        f=n.func
        obj=self.expr(f.value) if isinstance(f,ast.Attribute) else None
        args=[self.expr(arg) for arg in n.args]
        if isinstance(f,ast.Name):
            name=f.id
            if name=='range':
                _require(all(type(a) is int and abs(a)<=10**9 for a in args),_LIMIT)
                seq=range(*args)
                _require(len(seq)<=1024,_LIMIT)
                return self.value(list(seq))
            if name in ('sorted','list'):
                _require(len(args)==1 and type(args[0]) in _SEQS,_TYPE)
                _require(len(args[0])<=1024,_LIMIT)
                self.charge(len(args[0]))
            if name=='round' and len(args)>1:
                _require(type(args[1]) is int and abs(args[1])<=64,_LIMIT)
            if name in ('int','float') and args and type(args[0]) is str:
                _require(len(args[0])<=128,_LIMIT)
            if name=='str' and args:
                _require(type(args[0]) in _SCALARS,_TYPE)
            return self.value(_BUILTINS[name](*args))
        method=f.attr
        if type(obj) is str and method in _STR_METHODS:
            if method=='join':
                _require(len(args)==1 and type(args[0]) in _SEQS,_TYPE)
                seq=args[0]
                _require(all(type(v) is str for v in seq),_TYPE)
                _require(sum(map(len,seq))+max(len(seq)-1,0)*len(obj)<=4096,_LIMIT)
            if method=='replace':
                _require(len(args) in (2,3) and all(type(v) is str for v in args[:2]),_TYPE)
                old,new=args[:2]
                count=obj.count(old)
                if len(args)==3:
                    _require(type(args[2]) is int,_TYPE)
                    if args[2]>=0:count=min(count,args[2])
                _require(len(obj)+count*(len(new)-len(old))<=4096,_LIMIT)
            # The receiver has exact built-in type and the name is on the closed list above.
            return self.value(vars(str)[method](obj,*args))
        if type(obj) is list and method in _LIST_METHODS:
            if method=='append':
                _require(len(args)==1 and type(args[0]) in _SCALARS,_TYPE)
                _require(len(obj)<1024,_LIMIT)
                # Count the new entry only, so a complete 64-case batch of
                # character filters remains linear in the input length.
                size=_size(args[0])
                total=self.weights[id(obj)]+size
                self.space-=size
                _require(total<=8192 and self.space>=0,_LIMIT)
                self.weights[id(obj)]=total
            if method=='sort':
                self.charge(len(obj))
            result=vars(list)[method](obj,*args)
            if method in ('pop','remove','clear'):
                self.value(obj)
            return self.value(result)
        raise RuntimeFault(_RULE)

    def index(self,n):
        if isinstance(n,ast.Slice):
            return slice(*(self.expr(x) if x is not None else None for x in (n.lower,n.upper,n.step)))
        return self.expr(n)

    def expr(self,n):
        self.charge()
        if isinstance(n,ast.Name):
            _require(n.id in self.env,'变量未定义')
            return self.env[n.id]
        if isinstance(n,ast.Constant):
            return self.value(n.value)
        if isinstance(n,(ast.List,ast.Tuple)):
            items=[self.expr(x) for x in n.elts]
            return self.value(items if isinstance(n,ast.List) else tuple(items))
        if isinstance(n,ast.Subscript):
            seq=self.expr(n.value)
            _require(type(seq) in _SEQS,_TYPE)
            return self.value(seq[self.index(n.slice)])
        if isinstance(n,ast.IfExp):
            return self.expr(n.body if self.expr(n.test) else n.orelse)
        if isinstance(n,ast.BinOp):
            return self.binary(type(n.op),self.expr(n.left),self.expr(n.right))
        if isinstance(n,ast.UnaryOp):
            return self.value(_UNARY[type(n.op)](self.expr(n.operand)))
        if isinstance(n,ast.BoolOp):
            for expr in n.values:
                test=self.expr(expr)
                if bool(test)==isinstance(n.op,ast.Or):
                    return test
            return test
        if isinstance(n,ast.Compare):
            left=self.expr(n.left)
            for op,other in zip(n.ops,n.comparators):
                right=self.expr(other)
                if not _CMP[type(op)](left,right):
                    return False
                left=right
            return True
        if isinstance(n,ast.Call):
            return self.call(n)
        raise RuntimeFault(_RULE)

    def assign(self,n,x):
        if isinstance(n,ast.Name):
            self.env[n.id]=x
        elif isinstance(n,(ast.List,ast.Tuple)):
            _require(type(x) in _SEQS and len(x)==len(n.elts),_TYPE)
            for name,val in zip(n.elts,x):
                _require(isinstance(name,ast.Name))
                self.assign(name,val)
        elif isinstance(n,ast.Subscript):
            seq=self.expr(n.value)
            i=self.index(n.slice)
            _require(type(seq) is list and type(i) is int and type(x) in _SCALARS,_TYPE)
            seq[i]=x
            self.value(seq)
        else:
            raise RuntimeFault(_RULE)

    def block(self,body):
        for n in body:
            self.charge()
            if isinstance(n,ast.Return):
                raise _Return(self.expr(n.value))
            if isinstance(n,ast.Assign):
                self.assign(n.targets[0],self.expr(n.value))
            elif isinstance(n,ast.AugAssign):
                left=self.expr(n.target)
                result=self.binary(type(n.op),left,self.expr(n.value))
                if type(left) is list:
                    left[:]=result
                    self.weights[id(left)]=self.weights[id(result)]
                else:
                    self.assign(n.target,result)
            elif isinstance(n,ast.Expr):
                self.expr(n.value)
            elif isinstance(n,ast.If):
                self.block(n.body if self.expr(n.test) else n.orelse)
            elif isinstance(n,(ast.While,ast.For)):
                if isinstance(n,ast.For):
                    seq=self.expr(n.iter)
                    _require(type(seq) in _SEQS,_TYPE)
                    sequence=iter(seq)
                else:
                    sequence=None
                while True:
                    self.charge(2)
                    if sequence is None:
                        more=self.expr(n.test)
                    else:
                        item=next(sequence,self)
                        more=item is not self
                        if more:self.assign(n.target,item)
                    if not more:
                        self.block(n.orelse)
                        break
                    try:self.block(n.body)
                    except _Break:break
                    except _Continue:continue
            elif isinstance(n,ast.Break):
                raise _Break()
            elif isinstance(n,ast.Continue):
                raise _Continue()
            elif not isinstance(n,ast.Pass):
                raise RuntimeFault(_RULE)

    def solve(self,body):
        try:
            self.block(body)
        except _Return as result:
            value=result.args[0]
            _require(type(value) is str,_RESULT)
            _require(len(value)<=1024,_LENGTH)
            return value
        except (_Continue,_Break):
            raise RuntimeFault(_RULE) from None
        raise RuntimeFault(_RESULT)


def _rss():
    if _JOB_OBJECT:
        return  # The Job Object enforces the private memory limit in the kernel.
    # Darwin rejects finite DATA/AS limits. The interpreter also limits every
    # container, allocation and arithmetic operation before a large expansion.
    unit=1 if _DARWIN_LIMITS else 1024
    _require(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*unit<=96*1024*1024,_LIMIT)


@contextmanager
def _windows_job(process=None, *, kill_on_close=False, service=False, memory=None, processes=1):
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ('PerProcessUserTimeLimit', ctypes.c_int64),
            ('PerJobUserTimeLimit', ctypes.c_int64),
            ('LimitFlags', wintypes.DWORD),
            ('MinimumWorkingSetSize', ctypes.c_size_t),
            ('MaximumWorkingSetSize', ctypes.c_size_t),
            ('ActiveProcessLimit', wintypes.DWORD),
            ('Affinity', ctypes.c_size_t),
            ('PriorityClass', wintypes.DWORD),
            ('SchedulingClass', wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ('BasicLimitInformation', BasicLimits),
            ('IoInfo', ctypes.c_uint64 * 6),
            ('ProcessMemoryLimit', ctypes.c_size_t),
            ('JobMemoryLimit', ctypes.c_size_t),
            ('PeakProcessMemoryUsed', ctypes.c_size_t),
            ('PeakJobMemoryUsed', ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL

    limits = ExtendedLimits()
    process_time_limit = 0x2
    active_process_limit = 0x8
    process_memory_limit = 0x100
    limits.BasicLimitInformation.LimitFlags = (
        active_process_limit | process_memory_limit
    )
    if not service:
        limits.BasicLimitInformation.LimitFlags |= process_time_limit
        limits.BasicLimitInformation.PerProcessUserTimeLimit = 20_000_000  # 2 seconds in 100 ns units
    if kill_on_close:
        limits.BasicLimitInformation.LimitFlags |= 0x2000
    limits.BasicLimitInformation.ActiveProcessLimit = processes
    limits.ProcessMemoryLimit = (memory or (512 if service else 96)) * 1024 * 1024
    job = kernel.CreateJobObjectW(None, None)
    _require(job, _LIMIT)
    try:
        job_object_extended_limit_information = 9
        _require(kernel.SetInformationJobObject(
            job, job_object_extended_limit_information, ctypes.byref(limits), ctypes.sizeof(limits)
        ), _LIMIT)
        _require(kernel.AssignProcessToJobObject(job, process or kernel.GetCurrentProcess()), _LIMIT)
        yield
    finally:
        # The kernel retains the job and its limits while the assigned worker runs.
        kernel.CloseHandle(job)


def _windows_limits():
    with _windows_job():
        pass


def _limits():
    if _JOB_OBJECT:
        _windows_limits()
        return
    limits=[(resource.RLIMIT_CPU,2),(resource.RLIMIT_FSIZE,0),
            (resource.RLIMIT_CORE,0),(resource.RLIMIT_NOFILE,16)]
    if not _DARWIN_LIMITS:
        limits.extend(((resource.RLIMIT_DATA,128*1024*1024),(resource.RLIMIT_AS,384*1024*1024)))
    for category,limit in limits:
        hard=resource.getrlimit(category)[1]
        if hard!=resource.RLIM_INFINITY:limit=min(limit,hard)
        resource.setrlimit(category,(limit,limit))


_PACKET=450000


def _validate(source,inputs):
    _require(_valid_text(source,4000),'源码过长')
    _require(type(inputs) is list and len(inputs)<=64,'测试用例无效')
    _require(all(_valid_text(x,1024) for x in inputs),'工具输入过长')


def _worker():
    try:
        _limits()
        raw=sys.stdin.buffer.read(_PACKET+1)
        _require(len(raw)<=_PACKET,_LIMIT)
        source,inputs=json.loads(raw)
        _validate(source,inputs)
        _rss()
        body=_program(source)
        _rss()
        response=[_Machine(text).solve(body) for text in inputs]
    except RuntimeFault as exc:
        response=str(exc)
    except (OverflowError,MemoryError,RecursionError):
        response=_LIMIT
    except (ZeroDivisionError,IndexError):
        response='计算或索引错误'
    except (TypeError,ValueError):
        response=_TYPE
    except Exception:
        response=_FAILED
    wire=json.dumps(response,ensure_ascii=False,separators=(',',':')).encode('utf8')
    if len(wire)<=_PACKET:
        sys.stdout.buffer.write(wire)


def _batch(source,inputs):
    _validate(source,inputs)
    data=json.dumps([source,inputs],ensure_ascii=False,separators=(',',':')).encode('utf8')
    # Windows needs SystemRoot for side-by-side assemblies. Keep all other
    # parent environment variables out of the worker on every platform.
    env, folder = {}, os.path.abspath(os.sep)
    from platforms import capabilities
    if capabilities.windows_host():
        folder = os.path.dirname(sys.executable)  # an AppContainer cannot enter the root of the disk
        if 'SystemRoot' in os.environ:
            env['SystemRoot'] = os.environ['SystemRoot']
    try:
        completed=subprocess.run([sys.executable,'-I','-S','-B',os.path.abspath(__file__),'--worker'],
             input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,cwd=folder,  # an AppContainer has no null device
             close_fds=True,timeout=3,check=False)
    except subprocess.TimeoutExpired:
        raise RuntimeFault(_TIMEOUT) from None
    except (OSError,subprocess.SubprocessError):
        raise RuntimeFault(_FAILED) from None
    _require(completed.returncode==0 and len(completed.stdout)<=_PACKET,_LIMIT)
    try:
        result=json.loads(completed.stdout)
    except (ValueError,RecursionError):
        raise RuntimeFault(_FAILED) from None
    if type(result) is str and result in _ERRORS:
        raise RuntimeFault(result)
    _require(type(result) is list and len(result)==len(inputs) and
             all(_valid_text(item,1024) for item in result),_FAILED)
    return result


def run(source:str,text:str)->str:
    return _batch(source,[text])[0]


def check(source:str,cases:list[dict])->list[str]:
    _require(type(cases) is list and len(cases)<=64 and all(type(c) is dict and
        type(c.get('expected')) is str and type(c.get('input')) is str for c in cases),'测试用例无效')
    return _batch(source,[c['input'] for c in cases])


if __name__=='__main__' and sys.argv[1:]==['--worker']:
    _worker()
