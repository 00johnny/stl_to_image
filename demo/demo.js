// demo.js — Answers the page's requests from worker.js instead of a server.
{
  const box = document.getElementById('demo-state');
  const tell = text => { box.textContent = text; };
  const pageFetch = window.fetch.bind(window);
  const waiting = new Map();
  let worker, count = 0, kept = [];

  const failure = (status, error) => new Response(JSON.stringify({ error }), { status, headers: { 'Content-Type': 'application/json' } });

  function stop(error) {                    // everything asked of this worker ends here
    worker?.terminate();
    worker = null;
    for (const done of waiting.values()) done(failure(500, error));
    waiting.clear();
  }

  function start() {
    worker = new Worker('worker.js', { type: 'module' });
    worker.onerror = e => {
      console.error(e.message);
      stop('The demo could not start in this browser.');
      tell('The demo could not start. Use a current version of Chrome, Edge, Firefox or Safari, and reload the page.');
    };
    worker.onmessage = ({ data }) => {
      if (data.state) return tell(data.state + ' The first visit takes longest.');
      if (data.ready) return tell('Ready.');
      if (data.failed) {
        console.error(data.failed);
        stop('The demo could not load. Check your connection and reload the page.');
        return tell('The demo could not load. Check your connection and reload the page.');
      }
      if (data.crashed) {
        console.error(data.crashed);
        stop('This part was too much for the browser. Try a file with fewer triangles, or turn shading lines off.');
        return start();
      }
      waiting.get(data.id)?.(new Response(data.body, { status: data.status, headers: { 'Content-Type': data.type } }));
      waiting.delete(data.id);
    };
  }

  async function ask(path, options = {}) {
    const req = new Request(new URL(path, location.href), options);
    const body = await req.arrayBuffer(), id = ++count;
    if (!worker) start();
    return new Promise(done => {
      waiting.set(id, done);
      worker.postMessage({ id, method: req.method, path, type: req.headers.get('Content-Type'), body }, [body]);
    });
  }

  // Pictures and links can't be answered from here, so they get the files themselves.
  async function withFiles(resp) {
    const answer = await resp.json(), urls = [];
    const own = async path => {
      const file = await ask(path);
      if (!file.ok) throw new Error(path);
      urls.push(URL.createObjectURL(await file.blob()));
      return urls.at(-1);
    };
    try {
      answer.sheets = await Promise.all(answer.sheets.map(own));
      answer.pdf = await own(answer.pdf);
    } catch { return failure(500, 'The sheets could not be shown. Change a setting to draw them again.'); }
    kept.push(urls);
    if (kept.length > 3) kept.shift().forEach(URL.revokeObjectURL);
    return new Response(JSON.stringify(answer), { headers: { 'Content-Type': 'application/json' } });
  }

  window.fetch = async (url, options) => {
    if (typeof url !== 'string' || !url.startsWith('/api/')) return pageFetch(url, options);
    const resp = await ask(url, options);
    return resp.ok && /^\/api\/drawings(\/\w+\/numbers)?$/.test(url) ? withFiles(resp) : resp;
  };

  document.querySelectorAll('[data-sample]').forEach(btn => btn.addEventListener('click', async () => {
    try {
      const resp = await pageFetch(btn.dataset.sample);
      if (!resp.ok) throw new Error(resp.status);
      setFile(new File([await resp.blob()], btn.dataset.sample.split('/').pop()));     // setFile is the page's own
    } catch { tell('The sample could not be loaded. Check your connection and try again.'); }
  }));

  start();
}
