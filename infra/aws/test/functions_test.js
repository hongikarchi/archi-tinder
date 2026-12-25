// The two CloudFront functions of web.yaml, taken out of the template and run.   node functions_test.js
const fs = require('fs')
const vm = require('vm')
const text = fs.readFileSync(__dirname + '/../web.yaml', 'utf8')
function load(name) {
  const block = text.slice(text.indexOf(`\n  ${name}:`))
  const code = block.match(/FunctionCode: \|\n((?: {8,}.*\n|\n)+)/)[1]
  return vm.runInNewContext(code + '\nhandler')
}
const same = (what, got, wanted) => {
  if (JSON.stringify(got) !== JSON.stringify(wanted)) throw new Error(`${what}: ${JSON.stringify(got)}, not ${JSON.stringify(wanted)}`)
}
const site = load('SitePaths')
const path = uri => site({ request: { uri, headers: {} } }).uri
for (const [uri, wanted] of Object.entries({
  '/': '/index.html', '/login': '/index.html', '/board/12': '/index.html', '/user/a.b-c': '/index.html', '/people/': '/index.html',
  '/assets/index-BpgkpN2o.js': '/assets/index-BpgkpN2o.js', '/favicon.svg': '/favicon.svg', '/index.html': '/index.html',
  '/assets/gone.js': '/assets/gone.js',
})) same(uri, path(uri), wanted)
const visitor = load('VisitorAddress')({ request: { uri: '/api/v1/x/', headers: { 'x-forwarded-for': { value: '1.2.3.4' }, host: { value: 'h' } } }, viewer: { ip: '9.9.9.9' } })
same('address', [visitor.uri, Object.keys(visitor.headers)], ['/api/v1/x/', ['host']])
console.log('site paths and visitor address: ok')
