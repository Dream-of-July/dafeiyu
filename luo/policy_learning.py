"""Offline induction of a small program from synthetic examples. No conversation text."""
from itertools import combinations
from . import harness_policy as policy

# A starter set for the workbench. The model may supply its own examples when
# proposing a change. The negative cases prevent unrelated turns from changing.
START=[
    ('v1|group|history|0|none|keep,read:recent,prefer:find,prefer:recent','read:recent'),
    ('v1|private|history|0|none|keep,read:direct,prefer:direct,prefer:find','read:direct'),
    ('v1|group|activity|0|none|keep,read:recent,prefer:groups,prefer:recent,prefer:find','keep'),
    ('v1|private|history|1|miss|keep,prefer:direct,prefer:find','prefer:find'),
    ('v1|group|history|1|miss|keep,prefer:find,prefer:recent','prefer:find'),
    ('v1|group|history|1|hit|keep,stop,prefer:around,prefer:find,prefer:recent','keep'),
    ('v1|group|activity|1|miss|keep,prefer:groups,prefer:recent,prefer:find','keep'),
    ('v1|group|history|0|none|keep,prefer:find','keep'),
    ('v1|private|topics|1|miss|keep,prefer:find','keep'),
]

def starter():
    return [dict(input=x,expected=y) for x,y in START]

def synthesize(items):
    """Choose short rules consistent with all positives and negatives.

    All constants emitted are enumerated values from the host's protocol. Each
    output is conditional on the per-turn tool menu even on unseen inputs.
    """
    if type(items) is not list or not 3<=len(items)<=12:raise ValueError('需要三到十二条流程样例')
    samples=[]
    for row in items+policy.CASES:
        if type(row) is not dict or set(row)!={'input','expected'}:raise ValueError('流程样例无效')
        actions=policy._validate(row['input'])
        if row['expected'] not in actions:raise ValueError('样例动作不在菜单内')
        samples.append((row['input'].split('|'),actions,row['expected']))
    todo={i for i,(_,_,y) in enumerate(samples) if y!='keep'}
    if not todo:raise ValueError('样例中没有需要学习的动作')
    code=["def solve(text):","    p = text.split('|')","    if len(p) != 6 or p[0] != 'v1':","        return 'keep'",
          "    menu = p[5].split(',')"]
    while todo:
        options=[]
        for i in sorted(todo):
            values,_,action=samples[i]
            for n in range(1,5):
                for keys in combinations((2,4,3,1),n):
                    if 2 not in keys:continue
                    matches={j for j,(row,menu,_) in enumerate(samples)
                             if action in menu and all(row[k]==values[k] for k in keys)}
                    if any(samples[j][2]!=action for j in matches):continue
                    terms=[f'p[{k}] == {values[k]!r}' for k in keys]
                    if action=='stop' and 4 not in keys:terms.append("p[4] == 'hit'")
                    options.append((len(matches&todo),-len(terms),action,' and '.join(terms),matches))
        if not options:raise ValueError('这些流程样例互相矛盾')
        _,_,name,condition,covered=max(options,key=lambda x:x[:4])
        code.extend([f'    if {condition} and {name!r} in menu:',f'        return {name!r}'])
        todo-=covered
    return '\n'.join(code+["    return 'keep'"])

