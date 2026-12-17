#!/usr/bin/env node
/*
 * Build an OTA bundle of the React Native app and publish it to Odoo.
 * Copy to scripts/ota.js in the app project. Needs Node 18+, no packages.
 *
 *   ODOO_URL=https://erp.example.com  ODOO_API_KEY=xxxx   (OTA Manager's API key)
 *
 *   node scripts/ota.js release --platform android --build 42 --name "Fix payslip total" \
 *        [--notes "line 1\nline 2"] [--publish] [--rollout 10] [--mandatory]
 *        [--zip file.zip]   upload an existing zip instead of building
 *        [--build-only]     build the zip, upload nothing
 *        [--no-hermes]      do not compile to Hermes bytecode
 *   node scripts/ota.js list [--platform android] [--build 42]
 *   node scripts/ota.js publish <id> [--rollout 10]
 *   node scripts/ota.js rollout <id> <percent>
 *   node scripts/ota.js rollback <id>
 */
'use strict'
const fs = require('fs')
const path = require('path')
const zlib = require('zlib')
const { spawnSync } = require('child_process')

const BUNDLE_NAMES = { android: 'index.android.bundle', ios: 'main.jsbundle' }

function fail(message) {
  console.error('Error: ' + message)
  process.exit(1)
}

function parseArgs(argv) {
  const flags = new Set(['publish', 'mandatory', 'build-only', 'no-hermes'])
  const args = { _: [] }
  for (let i = 0; i < argv.length; i++) {
    if (!argv[i].startsWith('--')) { args._.push(argv[i]); continue }
    const key = argv[i].slice(2)
    if (flags.has(key)) args[key] = true
    else if (i + 1 < argv.length) args[key] = argv[++i]
    else fail('--' + key + ' needs a value')
  }
  return args
}

// ---------------- build ----------------------------------------------------
function run(command, commandArgs) {
  const windows = process.platform === 'win32'
  const result = spawnSync(windows ? `"${command}"` : command, commandArgs, { stdio: 'inherit', shell: windows })
  if (result.status !== 0) fail(path.basename(command) + ' failed')
}

function findHermesc() {
  const os = { darwin: 'osx-bin', linux: 'linux64-bin', win32: 'win64-bin' }[process.platform]
  const exe = process.platform === 'win32' ? 'hermesc.exe' : 'hermesc'
  return [process.env.HERMESC,
    path.join('node_modules', 'react-native', 'sdks', 'hermesc', os || '', exe),
    path.join('node_modules', 'hermes-compiler', 'hermesc', os || '', exe),
  ].filter(Boolean).map((p) => path.resolve(p)).find((p) => fs.existsSync(p))
}

function build(platform, args) {
  const out = path.join('ota', platform)
  const bundle = path.join(out, BUNDLE_NAMES[platform])
  fs.rmSync(out, { recursive: true, force: true })
  fs.mkdirSync(out, { recursive: true })
  run('npx', ['react-native', 'bundle', '--platform', platform, '--dev', 'false', '--entry-file', 'index.js',
    '--bundle-output', bundle, '--assets-dest', out])
  if (!args['no-hermes']) {
    const hermesc = findHermesc()
    // uploading plain JS by accident would be noticed only as a slow start-up, so stop here
    if (!hermesc) fail('hermesc not found. Set HERMESC=<path>, or pass --no-hermes if the app does not use Hermes')
    run(hermesc, ['-emit-binary', '-O', '-out', bundle + '.hbc', bundle])
    fs.renameSync(bundle + '.hbc', bundle)
  }
  return out
}

// ---------------- zip (deflate, no packages) --------------------------------
const CRC = Array.from({ length: 256 }, (_, n) => {
  let c = n
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
  return c >>> 0
})
function crc32(data) {
  let c = 0xffffffff
  for (let i = 0; i < data.length; i++) c = CRC[(c ^ data[i]) & 0xff] ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}

function listFiles(dir, prefix = '') {
  return fs.readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))
    .flatMap((e) => e.isDirectory()
      ? listFiles(path.join(dir, e.name), prefix + e.name + '/')
      : [{ name: prefix + e.name, file: path.join(dir, e.name) }])
}

function zipFolder(dir, target) {
  const parts = []
  const central = []
  let offset = 0
  const files = listFiles(dir)
  for (const { name, file } of files) {
    const data = fs.readFileSync(file)
    const packed = zlib.deflateRawSync(data, { level: 9 })
    const nameBytes = Buffer.from(name, 'utf8')
    const common = Buffer.alloc(26)          // the fields local and central headers share
    common.writeUInt16LE(20, 0)              // version needed
    common.writeUInt16LE(0x0800, 2)          // UTF-8 names
    common.writeUInt16LE(8, 4)               // deflate
    common.writeUInt32LE(0x00210000, 6)      // fixed date (1 Jan 1980): same input, same zip
    common.writeUInt32LE(crc32(data), 10)
    common.writeUInt32LE(packed.length, 14)
    common.writeUInt32LE(data.length, 18)
    common.writeUInt16LE(nameBytes.length, 22)
    const local = Buffer.alloc(4)
    local.writeUInt32LE(0x04034b50, 0)
    parts.push(local, common, nameBytes, packed)
    const entry = Buffer.alloc(46)
    entry.writeUInt32LE(0x02014b50, 0)
    entry.writeUInt16LE(20, 4)
    common.copy(entry, 6)
    entry.writeUInt32LE(offset, 42)
    central.push(entry, nameBytes)
    offset += 30 + nameBytes.length + packed.length
  }
  const directory = Buffer.concat(central)
  const end = Buffer.alloc(22)
  end.writeUInt32LE(0x06054b50, 0)
  end.writeUInt16LE(files.length, 8)
  end.writeUInt16LE(files.length, 10)
  end.writeUInt32LE(directory.length, 12)
  end.writeUInt32LE(offset, 16)
  fs.writeFileSync(target, Buffer.concat([...parts, directory, end]))
}

// ---------------- Odoo ------------------------------------------------------
async function odoo(method, route, { form, json } = {}) {
  const base = (process.env.ODOO_URL || '').replace(/\/+$/, '')
  const key = process.env.ODOO_API_KEY
  if (!base || !key) fail('Set ODOO_URL and ODOO_API_KEY')
  if (!base.startsWith('https://') && !/^http:\/\/(localhost|127\.0\.0\.1|192\.168\.|10\.)/.test(base)) {
    fail('ODOO_URL must use https (the API key would travel unprotected)')
  }
  const headers = { Authorization: 'Bearer ' + key }
  if (process.env.ODOO_DB) headers['X-Odoo-Database'] = process.env.ODOO_DB
  if (json) headers['Content-Type'] = 'application/json'
  const response = await fetch(base + '/api/mech/app/ota' + route,
    { method, headers, body: form || (json ? JSON.stringify(json) : undefined) })
  const text = await response.text()
  let reply
  try { reply = JSON.parse(text) } catch {
    fail(response.status === 401 ? 'The API key was refused (wrong or expired)' : `HTTP ${response.status} from ${base}`)
  }
  if (!reply.success) fail(`${response.status} ${reply.data && reply.data.message}`)
  return reply.data
}

const describe = (b) =>
  `#${b.id}  ${b.platform} build ${b.runtimeBuild}  v${b.bundleVersion}  ${b.state}  ${b.rolloutPercent}%  ` +
  `applied ${b.counts.applied}, failed ${b.counts.failed}, crashed ${b.counts.rolledBack}  "${b.name}"`

async function release(args) {
  const platform = args.platform
  if (!BUNDLE_NAMES[platform]) fail('--platform android|ios')
  if (!/^\d+$/.test(args.build || '')) fail('--build <native build number of the store app>')
  let zip = args.zip
  if (!zip) {
    const folder = build(platform, args)
    zip = path.join('ota', `${platform}-${args.build}.zip`)
    zipFolder(folder, zip)
  }
  console.log(`Zip: ${zip} (${(fs.statSync(zip).size / 1048576).toFixed(2)} MB)`)
  if (args['build-only']) return
  const form = new FormData()
  form.set('file', new Blob([fs.readFileSync(zip)], { type: 'application/zip' }), path.basename(zip))
  form.set('platform', platform)
  form.set('build', args.build)
  form.set('name', args.name || `OTA ${platform} ${args.build}`)
  if (args.notes) form.set('release_notes', args.notes.replace(/\\n/g, '\n'))
  if (args.mandatory) form.set('mandatory', 'true')
  if (args.publish) form.set('publish', 'true')
  form.set('rollout_percent', args.rollout || '10')
  const data = await odoo('POST', '/bundles', { form })
  console.log(data.message)
  console.log(describe(data.bundle))
}

async function main() {
  const args = parseArgs(process.argv.slice(2))
  const [command, id, value] = args._
  if (command === 'release') return release(args)
  if (command === 'list') {
    const query = new URLSearchParams()
    if (args.platform) query.set('platform', args.platform)
    if (args.build) query.set('build', args.build)
    const data = await odoo('GET', '/bundles?' + query)
    data.bundles.forEach((b) => console.log(describe(b)))
    return
  }
  if (!['publish', 'rollout', 'rollback'].includes(command) || !/^\d+$/.test(id || '')) {
    fail('Usage: ota.js release|list|publish <id>|rollout <id> <percent>|rollback <id>')
  }
  const json = {}
  if (command === 'publish' && args.rollout) json.rollout_percent = args.rollout
  if (command === 'rollout') json.rollout_percent = value
  const data = await odoo('POST', `/bundles/${id}/${command}`, { json })
  console.log(data.message)
  console.log(describe(data.bundle))
}

main().catch((error) => fail(error.message + (error.cause ? ` (${error.cause.message})` : '')))
