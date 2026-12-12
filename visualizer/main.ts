import mqtt from 'mqtt'

type Zone = { theta: number; valve_open: boolean; valve_fault: string | null }
type State = {
  tick: number
  sim_time: string
  sensors: Record<string, { measured: number; status: string }>
  zones: Record<string, Zone>
  pump: { on: boolean; fault: string | null }
  water: { tank_pct: number; used_today_m3: number }
}
const crops: Record<string, string> = { Z1: 'Corn', Z2: 'Potatoes', Z3: 'Strawberries', Z4: 'Grapes' }
const element = (id: string) => document.getElementById(id)!
const button = document.querySelector<HTMLButtonElement>('#inject')!
const client = mqtt.connect('ws://127.0.0.1:19001/mqtt')
let staleTimer: number
let pending = false

function idle(message: string) {
  clearTimeout(staleTimer)
  running = false
  clearTimeout(staleTimer)
  element('status').textContent = message
  document.body.classList.remove('live')
  button.disabled = true
  pending = false
}

function render(state: State) {
  element('tick').textContent = 'Tick ' + state.tick
  element('clock').textContent = state.sim_time.slice(0, 16).replace('T', ' ') + ' · 15 min / tick'
  element('tank').textContent = state.water.tank_pct.toFixed(1) + '%'
  ;(element('level') as HTMLMeterElement).value = state.water.tank_pct
  element('used').textContent = state.water.used_today_m3.toFixed(2) + ' m³'
  element('pump').textContent = state.pump.fault ? 'Offline' : state.pump.on ? 'On' : 'Off'
  element('zones').innerHTML = Object.entries(crops).map(([id, crop]) => {
    const zone = state.zones[id]
    const valve = zone.valve_fault ? 'Offline' : zone.valve_open ? 'Open' : 'Closed'
    return `<article class="${valve}"><b>${id}</b> ${crop}
      <strong>${zone.theta.toFixed(2)}%</strong>Soil moisture · Sensor <span id="sensor-${id}"></span>
      <footer>Valve <b>${valve}</b></footer></article>`
  }).join('')
  for (const id of Object.keys(crops)) {
    element('sensor-' + id).textContent = state.sensors['soil_vwc_' + id].status
  }
  button.disabled = !running || selected !== null || pending || Boolean(state.zones.Z1.valve_fault)
}

button.onclick = () => {
  if (!client.connected) return
  button.disabled = pending = true
  const fault = { type: 'valve_offline', target: 'valve_Z1', duration_ticks: 8 }
  client.publish('sim/inject', JSON.stringify(fault), { qos: 1 })
  window.setTimeout(() => { pending = false }, 3000)
}

type Entry = { tick: number; type: string; label: string }
const states: State[] = []
const events: Entry[] = []
const seek = document.querySelector<HTMLInputElement>('#seek')!
const canvas = document.querySelector('canvas')!
const filter = document.querySelector<HTMLSelectElement>('#filter')!
const zone = document.querySelector<HTMLSelectElement>('#zone')!
let selected: number | null = null
let running = false

function draw(tick: number) {
  const width = canvas.clientWidth
  const height = canvas.clientHeight
  const ctx = canvas.getContext('2d')!
  canvas.width = width * 2
  canvas.height = height * 2
  ctx.scale(2, 2)
  const first = Number(seek.min)
  const span = states.length - 1 - first
  const x = (n: number) => 38 + (width - 56) * (n - first) / Math.max(1, span)
  const y = (v: number) => height - 26 - (height - 44) * v / 50
  ctx.font = '11px system-ui'
  ctx.fillStyle = '#5c7168'
  for (let v = 0; v <= 50; v += 10) {
    ctx.fillText(v + '%', 3, y(v) + 4)
    ctx.fillRect(38, y(v), width - 56, 0.18)
  }
  ctx.textAlign = 'center'
  for (let n = 0; n <= 4; n++) {
    const t = first + Math.round(span * n / 4)
    ctx.fillText(String(t), x(t), height - 4)
  }
  states.forEach(s => {
    if (s.zones[zone.value].valve_fault) {
      ctx.fillStyle = '#ffd8bf'
      ctx.fillRect(x(s.tick), 12, Math.max(2, x(1) - x(0)), height - 38)
    }
  })
  for (const point of events) {
    if (point.type !== 'command') continue
    ctx.fillStyle = '#354439'
    ctx.fillText('◆', x(point.tick), 10)
  }
  for (const sensor of [true, false]) {
    ctx.beginPath()
    ctx.strokeStyle = sensor ? '#829cda' : '#11785d'
    ctx.lineWidth = sensor ? 1 : 2.5
    let previous = -2
    states.forEach(s => {
      const reading = s.sensors['soil_vwc_' + zone.value]
      if (sensor && /offline|dropped/.test(reading.status)) return
      const value = sensor ? reading.measured : s.zones[zone.value].theta
      if (s.tick === previous + 1) ctx.lineTo(x(s.tick), y(value))
      else ctx.moveTo(x(s.tick), y(value))
      previous = s.tick
    })
    ctx.stroke()
  }
  ctx.fillStyle = '#162d24'
  ctx.fillRect(x(tick), 12, 1, height - 38)
}

function display() {
  const last = states.length - 1
  const tick = selected ?? last
  if (!states[tick]) return
  render(states[tick])
  if (running) element('status').textContent = selected === null ? 'Live' : 'Viewing history'
  seek.max = String(last)
  seek.value = String(tick)
  element('position').textContent = (selected === null ? 'Latest' : 'History') + ' · Tick ' + tick + ' / ' + last
  element('live').textContent = running ? 'Go live' : 'Latest'
  element('events').querySelectorAll('button').forEach(el => el.classList.toggle('active', el.dataset.tick === String(tick)))
  draw(tick)
}

function inspect(tick: number) {
  if (!states[tick]) return
  selected = tick
  display()
}
seek.oninput = () => inspect(+seek.value)
canvas.onclick = e => inspect(Math.max(+seek.min, Math.min(+seek.max,
  +seek.min + Math.round((e.offsetX - 38) / (canvas.clientWidth - 56) * (+seek.max - +seek.min)))))
element('live').onclick = () => {
  selected = null
  element('events').scrollTop = 0
  display()
}
zone.onchange = display
window.onresize = display

function showEntry(entry: Entry) {
  if (filter.value === 'key' ? entry.type === 'forecast' : !['all', entry.type].includes(filter.value)) return
  const item = document.createElement('li')
  const link = document.createElement('button')
  link.dataset.tick = String(entry.tick)
  link.onclick = () => inspect(entry.tick)
  const title = document.createElement('b')
  title.textContent = 'Tick ' + entry.tick + ' · ' + entry.type
  title.className = entry.type
  link.append(title, entry.label)
  item.append(link)
  const list = element('events')
  const follow = selected === null && list.scrollTop < 2
  list.prepend(item)
  if (follow) list.scrollTop = 0
}
filter.onchange = () => {
  element('events').replaceChildren()
  events.forEach(showEntry)
  display()
}

function ingest(data: any) {
  if (data.type === 'run_start') {
    idle('Starting simulation')
    selected = null
    states.length = events.length = 0
    element('events').replaceChildren()
  }
  if (data.type === 'state') {
    if (!states.length) seek.min = String(data.tick)
    states[data.tick] = data
    return
  }
  let label = data.type.replaceAll('_', ' ')
  if (data.type === 'command') {
    const value = data.payload?.value
    const action = value?.action ?? String(value)
    label = [data.agent_id, data.actuator, action, data.accepted ? 'Accepted' : 'Rejected · ' + data.reason].join(' · ')
  }
  if (data.type === 'fault') label = [data.fault.target, data.fault.type, data.action].join(' · ')
  if (data.type === 'forecast') label = 'Rain in 6 h · ' + data.published.rain_mm[0] + ' mm'
  if (data.type === 'run_start') label = data.scenario + ' · Seed ' + data.seed
  if (data.type === 'disturbance_set') label = data.name + ' · ' + JSON.stringify(data.params)
  const entry = {tick: data.tick ?? Math.max(0, states.length - 1), type: data.type, label}
  events.push(entry)
  showEntry(entry)
}

const logFile = document.querySelector<HTMLInputElement>('#log')!
logFile.onchange = async () => {
  const file = logFile.files?.[0]
  if (!file) return
  try {
    const rows = (await file.text()).trim().split('\n').map(line => JSON.parse(line))
    if (rows[0]?.type !== 'run_start' || !rows.some(row => row.type === 'state')) throw Error()
    client.end(true)
    rows.forEach(ingest)
    idle('Saved run')
    display()
  } catch {
    alert('Choose a simulator events.jsonl file.')
  }
}

client.on('connect', () => {
  idle('Waiting for simulator')
  client.subscribe(['sim/truth/state', 'sim/truth/event', 'sim/inject/ack'], error => {
    if (error) idle('Subscription failed')
  })
})
client.on('close', () => { if (!client.disconnecting) idle('Disconnected') })
client.on('message', (topic, bytes) => {
  let data
  try { data = JSON.parse(bytes.toString()) } catch { return }
  if (typeof data?.type !== 'string' && topic !== 'sim/inject/ack') return
  if (topic === 'sim/inject/ack') {
    pending = false
    return
  }
  ingest(data)
  if (data.type === 'state') {
    running = true
    clearTimeout(staleTimer)
    staleTimer = window.setTimeout(() => idle('No recent data'), 4500)
    document.body.classList.add('live')
    display()
  }
  if (data.type === 'run_end') idle('Simulation ended')
})
