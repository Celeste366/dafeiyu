'use strict';
// Loads the workbench. If a module is missing or broken, say so instead of showing an empty window.
import('/ui-main.mjs').then(m => m.start()).catch(error => {
  console.error(error);
  const box = document.querySelector('#body');
  if (!box) return;
  box.innerHTML = '<div class="boot"><b>无法打开工作台</b><span></span><button type="button" class="btn">重试</button></div>';
  box.querySelector('span').textContent = '页面文件载入不完整。大肥鱼仍在正常运行，不受影响。';
  box.querySelector('button').onclick = () => location.reload();
});
