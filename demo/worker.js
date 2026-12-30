// worker.js — Runs the app's Python code beside the page, so that the page stays responsive.
// build.py fills in the names of the packages that Pyodide doesn't have itself.
const PYODIDE = 'https://cdn.jsdelivr.net/pyodide/v314.0.8/full/';
const OWN = ['WHEELS'];
const THEIRS = ['numpy', 'scipy', 'matplotlib', 'pillow', 'networkx', 'charset-normalizer', 'jinja2', 'markupsafe', 'click'];

const say = text => postMessage({ state: text });

async function start() {
  say('Loading Python…');
  const { loadPyodide } = await import(PYODIDE + 'pyodide.mjs');
  const py = await loadPyodide({ indexURL: PYODIDE, env: { HOME: '/home/pyodide', MAX_UPLOAD_MB: 'MAX_MB', KEEP_DRAWINGS: '4', MPLBACKEND: 'agg' } });
  say('Loading the drawing engine…');
  const problems = [];
  await py.loadPackage([...THEIRS, ...OWN.map(name => new URL('wheels/' + name, location.href).href)],
    { messageCallback: () => {}, errorCallback: text => problems.push(text) });
  const code = await fetch('app.zip');
  if (!code.ok) throw new Error('app.zip: ' + code.status);
  py.unpackArchive(await code.arrayBuffer(), 'zip', { extractDir: '/home/pyodide/app' });
  say('Starting the drawing engine…');
  try {
    py.runPython("import sys; sys.path.insert(0, '/home/pyodide/app'); import in_browser");
  } catch (err) {
    throw new Error([...problems, err.message].join('\n'));
  }
  return py.globals.get('in_browser').answer;
}

const ready = start();
ready.then(() => postMessage({ ready: true }), err => postMessage({ failed: String(err.message ?? err) }));

let last = ready.catch(() => {});
onmessage = ({ data: { id, method, path, type, body } }) => {
  last = last.then(async () => {            // one at a time, in the order asked
    try {
      const reply = (await ready)(method, path, type, new Uint8Array(body));
      const [status, contentType, content] = reply.toJs();
      reply.destroy();
      postMessage({ id, status, type: contentType, body: content }, [content.buffer]);
    } catch (err) {                         // the app answers its own errors, so this is Python itself, most likely out of memory
      postMessage({ id, crashed: String(err.message ?? err) });
    }
  });
};
