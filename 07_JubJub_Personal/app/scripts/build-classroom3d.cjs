// Preserve the team preview; generate the embedded document with the app-only bridge.
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../..');
let html = fs.readFileSync(path.join(root, 'Claude outputs/room_04_3d_preview.html'), 'utf8');
const bridge = `<script>window.addEventListener('message', function(event) {
 if (event.source !== window.parent || !event.data || event.data.type !== 'classroom-live') return;
 window.__classroomLive = event.data;
 window.updateClassroomLive?.(event.data);
});</script>`;
html = html.replace(
  '</head>',
  `<style>header,footer,#pin,#hint{display:none!important}#stage{height:100%}html,body{height:100%;margin:0}</style>${bridge}</head>`,
);
const overlay = fs.readFileSync(path.join(root, 'app/src/screens/map/classroom3dOverlay.txt'), 'utf8');
html = html.replace('const tmp = new THREE.Vector3();', overlay + '\nconst tmp = new THREE.Vector3();');
html = html.replace('enableZoom: false', 'enableZoom: true');
html = html.replace(
  'window.__ready = true;',
  "window.__ready = true;window.ReactNativeWebView?.postMessage('classroom-ready');if(window.parent!==window)window.parent.postMessage('classroom-ready','*');",
);
html = html.replace(
  '} catch (err) { msg.textContent',
  "} catch (err) { window.ReactNativeWebView?.postMessage('classroom-error');if(window.parent!==window)window.parent.postMessage('classroom-error','*');msg.textContent",
);
// Bundle the original Three.js version so the app does not depend on a CDN.
const moduleScript = html.match(/<script type="module">([\s\S]*?)<\/script>/);
if (!moduleScript) throw new Error('The preview module script is missing');
const bundled = require('esbuild').buildSync({
  stdin: { contents: moduleScript[1], resolveDir: path.join(root, 'app') },
  bundle: true,
  write: false,
  format: 'iife',
  minify: true,
  target: 'es2020',
  legalComments: 'inline',
}).outputFiles[0].text;
html = html.replace(/<script type="importmap">[\s\S]*?<\/script>/, '');
html = html.replace(moduleScript[0], () => '<script>' + bundled.replace(/<\/script/gi, '<\\/script') + '</script>');
fs.writeFileSync(path.join(root, 'app/src/generated/classroom3dDocument.json'), JSON.stringify({ html }) + '\n');
