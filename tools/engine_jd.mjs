// Fetch full job descriptions through the scan engine's own reader.
//   node engine_jd.mjs <engine_dir>   (URL list as JSON on stdin)
// Prints one JSON object {url: text_or_null} on stdout and nothing else.
// A host with no public description API, or a failed request, gives null.
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const CONCURRENCY = 4;

// Keep stdout clean for the result object.
console.log = console.info = console.warn = (...args) => console.error(...args);

const engineDir = process.argv[2];
if (!engineDir) {
  console.error('usage: node engine_jd.mjs <engine_dir>');
  process.exit(1);
}

async function readStdin() {
  const chunks = [];
  for await (const chunk of process.stdin) chunks.push(chunk);
  return Buffer.concat(chunks).toString('utf8');
}

const urls = JSON.parse(await readStdin());
const { fetchJdText } = await import(pathToFileURL(join(engineDir, 'jd-years.mjs')).href);
const boardCache = new Map();
const out = {};
let next = 0;

async function worker() {
  while (next < urls.length) {
    const url = urls[next++];
    try {
      const text = await fetchJdText(url, { boardCache });
      out[url] = typeof text === 'string' && text ? text : null;
    } catch (err) {
      console.error(`${url}: ${err?.message ?? err}`);
      out[url] = null;
    }
  }
}

await Promise.all(Array.from({ length: Math.min(CONCURRENCY, urls.length) }, worker));
process.stdout.write(`${JSON.stringify(out)}\n`);
