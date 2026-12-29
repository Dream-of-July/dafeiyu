import assert from 'node:assert/strict';
import {tolerant} from '../web/profile_gateway.mjs';

function object(text){
  try{
    const v=JSON.parse(text);
    return v&&typeof v==='object'&&!Array.isArray(v)
  }catch{return false}
}
function balanced(text){
  // First top-level {...} that parses as an object; string and escape aware.
  for(let start=text.indexOf('{');start>=0;start=text.indexOf('{',start+1)){
    let depth=0,quoted=false,escaped=false;
    for(let i=start;i<text.length;i++){
      const ch=text[i];
      if(quoted){
        if(escaped)escaped=false;
        else if(ch==='\\')escaped=true;
        else if(ch==='"')quoted=false;
        continue
      }
      if(ch==='"')quoted=true;
      else if(ch==='{')depth++;
      else if(ch==='}'&&--depth===0){
        const piece=text.slice(start,i+1);
        if(object(piece))return piece;
        break
      }
    }
  }
  return ''
}
// Third-party models often wrap the JSON in prose or fences. Recover it; if the task wants a chat
// packet (luo/turns.py move schema) and nothing parses, treat the plain text as an answer.
function oldTolerant(content,wantMove=false){
  if(typeof content!=='string')return content;
  const text=content.replace(/<think>[\s\S]*?<\/think>/gi,'').trim();
  if(object(text))return text;
  for(const m of text.matchAll(/```[a-z]*\s*([\s\S]*?)\s*```/gi)){
    const inner=m[1].trim();
    if(object(inner))return inner;
    const found=balanced(inner);
    if(found)return found
  }
  const found=balanced(text);
  if(found)return found;
  if(wantMove&&text&&!/^[{[]/.test(text))return JSON.stringify({move:'answer',text});
  return text
}

let seed=317;
function random(n){seed=(Math.imul(seed,1664525)+1013904223)>>>0;return (seed>>>8)%n}
const pick=xs=>xs[random(xs.length)];
const examples=['好的，结果如下：\n```json\n{"answer":"chat","note":"a}b"}\n```\n以上。','你好呀',' prose {"answer":"yes"} end','```json\n {"move":"answer","text":"ok"}\n```',
  '<think>reason {"x":1}</think> {"a":2}', 'not JSON','{oops {"x":1}', '{"bad":"{\"x\":1}"}',
  '{"bad": [1, {"z":true}, 2}', '{"broken":"x {"valid":123}', '[]', ' {"a":"}"} ', '{"x":01}', '😀'];
const symbols=['{','}', '[',']','"','\\',',',':','0','1','-','e','null','true',' ','\t','\n','abc','😃','```','<think>','</think>'];
for(let i=0;i<4000;i++){
  let broken='';
  for(let j=random(80);j>0;j--)broken+=pick(symbols);
  const good=JSON.stringify({n:random(100),nested:[{a:pick(symbols),b:[false,null,1.2e-7]}],s:broken});
  examples.push(broken,broken+good,good+broken,'```json\n'+broken+good+'\n```',good);
}
for(const input of examples)for(const move of [false,true])
  assert.equal(tolerant(input,move),oldTolerant(input,move),JSON.stringify(input));
// Also exercise the full reverse scan when an unmatched prefix has a valid suffix.
const nested='{'.repeat(31998)+'{}';
assert.equal(tolerant(nested),'{}');
const input='{'.repeat(32000);
const start=performance.now();
assert.equal(tolerant(input),input);
const elapsed=performance.now()-start;
assert.ok(elapsed<20,`32000 unmatched braces: ${elapsed.toFixed(2)} ms`);
console.log(`PASS ${examples.length*2} comparisons; 32000 braces: ${elapsed.toFixed(2)} ms`);
