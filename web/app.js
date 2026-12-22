'use strict';
// Loads the workbench. If a module is missing or broken, say so instead of showing an empty window.
import('/ui-main.mjs').then(m => m.start()).catch(error => {
  console.error(error);
  const box = document.querySelector('#body');
  if (!box) return;
  box.innerHTML = '<div class="boot"><b>工作台没有打开</b><span></span><button type="button" class="btn">再试一次</button></div>';
  box.querySelector('span').textContent = '页面文件没有读全。她还在正常运行，不受影响。';
  box.querySelector('button').onclick = () => location.reload();
});
