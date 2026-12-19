import mqtt from 'mqtt'

type Zone = {
  theta: number
  valve_open: boolean
  valve_fault: string | null
  theta_stress: number
  theta_fc: number
}
type Weather = { air_temp_c: number; rh_pct: number; wind_m_s: number; rain_mm: number; solar_w_m2?: number }
type Forecast = { tick: number; rain_mm: number[]; rain_prob: number[]; horizon_h?: number[] }
type State = {
  tick: number
  sim_time: string
  sensors: Record<string, { measured: number; status: string }>
  zones: Record<string, Zone>
  weather?: Weather
  last_step?: { tick?: number; zones?: Record<string, { water_m3: number }> }
  pump: { on: boolean; fault: string | null }
  water: { tank_pct: number; used_today_m3: number }
}
const crops: Record<string, string> = { Z1: 'Corn', Z2: 'Potatoes', Z3: 'Strawberries', Z4: 'Grapes' }
const element = (id: string) => document.getElementById(id)!
const button = document.querySelector<HTMLButtonElement>('#inject')!
const injectZone = document.querySelector<HTMLSelectElement>('#inject-zone')!
const client = mqtt.connect('ws://127.0.0.1:19001/mqtt')
let staleTimer: number
let pending = false
// Dane obliczone przez SensorAgent, oddzielone od stanu symulatora.
const estimates = new Map<string, string>()
const forecasts: Forecast[] = []

function idle(message: string) {
  clearTimeout(staleTimer)
  running = false
  element('status').textContent = message
  document.body.classList.remove('live')
  button.disabled = true
  pending = false
}

function moistureClass(zone: Zone) {
  if (!Number.isFinite(zone.theta_stress) || !Number.isFinite(zone.theta_fc)) return ''
  if (zone.theta < zone.theta_stress) return 'Stress'
  if (zone.theta > zone.theta_fc) return 'Wet'
  if (zone.theta < zone.theta_stress + 1.5) return 'Near'
  return ''
}

function forecastAt(tick: number) {
  let found: Forecast | undefined
  for (const item of forecasts) if (item.tick <= tick) found = item
  return found
}

function forecastText(forecast: Forecast | undefined, index: number) {
  const mm = forecast?.rain_mm?.[index]
  const prob = forecast?.rain_prob?.[index]
  if (!Number.isFinite(mm) || !Number.isFinite(prob)) return '—'
  return mm!.toFixed(1) + ' mm · ' + Math.round(prob! * 100) + '%'
}

function renderWeather(state: State) {
  const weather = state.weather
  element('temp').textContent = weather ? weather.air_temp_c.toFixed(1) + ' °C' : '—'
  element('rain').textContent = weather ? weather.rain_mm.toFixed(1) + ' mm' : '—'
  element('wind').textContent = weather ? weather.wind_m_s.toFixed(1) + ' m/s' : '—'
  element('rh').textContent = weather ? weather.rh_pct.toFixed(0) + '%' : '—'
  const forecast = forecastAt(state.tick)
  element('fc6').textContent = forecastText(forecast, 0)
  element('fc24').textContent = forecastText(forecast, 1)
  element('fc48').textContent = forecastText(forecast, 2)
}

function rememberForecast(tick: number, payload: any) {
  if (!Number.isInteger(tick) || !Array.isArray(payload?.rain_mm) || !Array.isArray(payload?.rain_prob)) return
  forecasts.push({ tick, rain_mm: payload.rain_mm, rain_prob: payload.rain_prob, horizon_h: payload.horizon_h })
}

function render(state: State) {
  element('tick').textContent = 'Tick ' + state.tick
  element('clock').textContent = state.sim_time.slice(0, 16).replace('T', ' ') + ' · 15 min / tick'
  element('tank').textContent = state.water.tank_pct.toFixed(1) + '%'
  ;(element('level') as HTMLMeterElement).value = state.water.tank_pct
  element('used').textContent = state.water.used_today_m3.toFixed(2) + ' m³'
  element('pump').textContent = state.pump.fault ? 'Offline' : state.pump.on ? 'On' : 'Off'
  renderWeather(state)
  element('zones').innerHTML = Object.entries(crops).map(([id, crop]) => {
    const zone = state.zones[id]
    const water = state.last_step?.zones?.[id]?.water_m3
    const valve = zone.valve_fault ? 'Offline' : zone.valve_open ? 'Open' : 'Closed'
    const moisture = moistureClass(zone)
    const margin = Number.isFinite(zone.theta_stress) ? zone.theta - zone.theta_stress : null
    const marginClass = margin == null ? '' : margin < 0 ? 'margin-bad' : margin < 1.5 ? 'margin-near' : ''
    const band = Number.isFinite(zone.theta_stress) && Number.isFinite(zone.theta_fc)
      ? zone.theta_stress.toFixed(1) + ' / ' + zone.theta_fc.toFixed(1) + '%' : '—'
    const marginText = margin == null ? '—' : (margin >= 0 ? '+' : '') + margin.toFixed(2) + ' pp'
    return `<article class="${[valve, moisture].filter(Boolean).join(' ')}"><b>${id}</b> ${crop}
      <strong>${zone.theta.toFixed(2)}%<small> actual</small></strong>
      <dl><dt>Stress / FC</dt><dd>${band}</dd>
      <dt>To stress</dt><dd class="${marginClass}">${marginText}</dd>
      <dt>Sensor</dt><dd id="sensor-${id}"></dd>
      <dt>Agent</dt><dd id="agent-${id}"></dd>
      <dt>Water, last tick</dt><dd>${water == null ? '—' : water.toFixed(2) + ' m³'}</dd>
      <dt>Valve</dt><dd><b>${valve}</b></dd></dl></article>`
  }).join('')
  for (const id of Object.keys(crops)) {
    const reading = state.sensors['soil_vwc_' + id]
    const value = /offline|dropped/.test(reading.status) ? '' : reading.measured.toFixed(2) + '% · '
    element('sensor-' + id).textContent = value + reading.status
    element('agent-' + id).textContent = estimates.get(state.tick + ':' + id) ?? '—'
  }
  button.disabled = !running || selected !== null || pending || Boolean(state.zones[injectZone.value]?.valve_fault)
}

button.onclick = () => {
  if (!client.connected) return
  button.disabled = pending = true
  const fault = { type: 'valve_offline', target: 'valve_' + injectZone.value, duration_ticks: 8 }
  client.publish('sim/inject', JSON.stringify(fault), { qos: 1 })
  window.setTimeout(() => { pending = false }, 3000)
}

type Entry = { tick: number; type: string; label: string; actuator?: string; head?: string; tag?: string; note?: string }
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
  const current = states[tick]?.zones[zone.value]
  if (current && Number.isFinite(current.theta_stress) && Number.isFinite(current.theta_fc)) {
    const yFc = y(current.theta_fc)
    const yStress = y(current.theta_stress)
    ctx.fillStyle = 'rgba(17,120,93,0.08)'
    ctx.fillRect(38, yFc, width - 56, Math.max(1, yStress - yFc))
    ctx.setLineDash([5, 4])
    ctx.lineWidth = 1.2
    ctx.beginPath()
    ctx.strokeStyle = '#2f6f9f'
    ctx.moveTo(38, yFc)
    ctx.lineTo(width - 18, yFc)
    ctx.stroke()
    ctx.beginPath()
    ctx.strokeStyle = '#bc4819'
    ctx.moveTo(38, yStress)
    ctx.lineTo(width - 18, yStress)
    ctx.stroke()
    ctx.setLineDash([])
    ctx.fillStyle = '#2f6f9f'
    ctx.textAlign = 'left'
    ctx.fillText('FC', width - 34, yFc - 3)
    ctx.fillStyle = '#bc4819'
    ctx.fillText('stress', width - 52, yStress - 3)
    ctx.textAlign = 'center'
  }
  states.forEach(s => {
    if (s.zones[zone.value].valve_fault) {
      ctx.fillStyle = '#ffd8bf'
      ctx.fillRect(x(s.tick), 12, Math.max(2, x(1) - x(0)), height - 38)
    }
  })
  for (const point of events) {
    if (point.type !== 'command' || !['pump_P1', 'valve_' + zone.value].includes(point.actuator ?? '')) continue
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
injectZone.onchange = display
window.onresize = display

filter.add(new Option('Agent messages', 'agents'))
const agentEvents = new Set(['plan', 'verdict', 'decision', 'notify', 'msg'])

function part(name: string, content: string, className = '') {
  const el = document.createElement(name)
  el.textContent = content
  el.className = className
  return el
}

// Treść wiadomości jako tekst "pole: wartość" zamiast surowego JSON-a, bez pustych pól.
function text(value: any): string {
  if (Array.isArray(value)) return value.map(text).join('; ')
  if (value === null || typeof value !== 'object') return String(value)
  return Object.entries(value).filter(([, v]) => v != null)
    .map(([key, v]) => key + ': ' + text(v)).join(', ')
}

function showEntry(entry: Entry) {
  if (filter.value === 'agents') {
    if (!agentEvents.has(entry.type)) return
  } else if (filter.value === 'key' ? entry.type === 'forecast' : !['all', entry.type].includes(filter.value)) return
  const item = document.createElement('li')
  const link = document.createElement('button')
  link.dataset.tick = String(entry.tick)
  link.onclick = () => inspect(entry.tick)
  const tag = entry.tag ?? ''
  const tone = /reject|refuse|failure|critical|warning/i.test(tag) ? 'bad' : /accept|agree/i.test(tag) ? 'good' : ''
  link.append(part('small', 'Tick ' + entry.tick + ' · ' + entry.type, entry.type))
  if (entry.head || tag) link.append(part('b', entry.head ?? ''), part('span', tag, 'tag ' + tone))
  link.append(part('div', entry.label))
  if (entry.note) link.append(part('small', entry.note))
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
    estimates.clear()
    forecasts.length = 0
    element('events').replaceChildren()
  }
  if (data.type === 'state') {
    if (!states.length) seek.min = String(data.tick)
    states[data.tick] = data
    return
  }
  let label = data.type.replaceAll('_', ' ')
  let head, tag, note
  if (data.type === 'run_end' && Number.isFinite(data.used_total_m3)) {
    label = (data.interrupted ? 'Interrupted' : 'Completed') + ' · Total water ' + data.used_total_m3.toFixed(2) + ' m³'
  }
  if (data.type === 'runner') label = data.action
  if (data.type === 'phantom_forecast' && data.event) {
    const {mm, start_tick, duration_ticks} = data.event
    label = 'False rain forecast · ' + mm + ' mm · from tick ' + start_tick + ' for ' + duration_ticks + ' ticks'
  }
  if (data.type === 'inject_rejected') label = 'Rejected · ' + data.reason
  if (data.type === 'command') {
    const value = data.payload?.value
    const action = value?.action === 'open' ? 'open ' + value.duration_min + ' min'
      : typeof value === 'boolean' ? (value ? 'on' : 'off') : value?.action ?? String(value)
    head = [data.agent_id, data.actuator].filter(Boolean).join(' → ') + ' · ' + action
    tag = data.accepted ? 'Accepted' : 'Rejected · ' + data.reason
    label = data.payload?.reason ?? ''
    note = data.cmd_id
  }
  if (data.type === 'fault') label = [data.fault.target, data.fault.type, data.action].join(' · ')
  if (data.type === 'forecast') {
    rememberForecast(data.tick, data.published)
    label = 'Rain in 6 h · ' + data.published.rain_mm[0] + ' mm'
  }
  if (data.type === 'run_start') label = data.scenario + ' · Seed ' + data.seed
  if (data.type === 'disturbance_set') label = data.name + ' · ' + JSON.stringify(data.params)
  const entry = {tick: data.tick ?? Math.max(0, states.length - 1), type: data.type, label, actuator: data.actuator, head, tag, note}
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
  client.subscribe(['sim/truth/state', 'sim/truth/event', 'sim/inject/ack',
    'agro/forecast', 'agro/plan', 'agro/plan/verdict', 'agro/log/decision', 'agro/notify',
    'agro/zone/+/state', 'agro/agents/+/msg'], { qos: 1 }, error => {
    if (error) idle('Subscription failed')
  })
})
client.on('close', () => { if (!client.disconnecting) idle('Disconnected') })
client.on('message', (topic, bytes) => {
  let data
  try { data = JSON.parse(bytes.toString()) } catch { return }
  if (topic.startsWith('agro/')) {
    if (!Number.isInteger(data?.tick) || data.tick < 0) return
    if (topic === 'agro/forecast') {
      rememberForecast(data.tick, data)
      const shown = selected ?? states.length - 1
      if (states[shown]) renderWeather(states[shown])
      return
    }
    if (topic.startsWith('agro/zone/')) {
      if (!Object.hasOwn(crops, data.zone) || topic !== 'agro/zone/' + data.zone + '/state'
        || !['ok', 'stale', 'faulty'].includes(data.quality)) return
      const summary = (Number.isFinite(data.vwc_pct) ? data.vwc_pct.toFixed(2) + '% · ' : '') + data.quality
      estimates.set(data.tick + ':' + data.zone, summary)
      if (data.tick === (selected ?? states.length - 1)) element('agent-' + data.zone).textContent = summary
      return
    }
    const direct = topic.startsWith('agro/agents/')
    const body = direct ? data : data.content ?? data
    const reasons = Array.isArray(body.reasons) ? body.reasons.join(', ') : ''
    const items = Array.isArray(body.items) ? body.items.map((item: any) =>
      [item?.zone, item?.duration_min + ' min', item?.start].filter(Boolean).join(' · ')).join(', ') : ''
    const entry = {
      tick: data.tick, type: topic.split('/').pop()!,
      head: data.from ? data.from + ' → ' + data.to : data.agent_id ?? '',
      tag: data.performative ?? body.verdict ?? data.level ?? '',
      label: [items, body.rationale, reasons, body.fallback && 'Fallback', data.text,
        direct && text(data.content ?? data.payload)].filter(Boolean).join(' · '),
      note: [data.conversation_id, data.type, body.plan_id, body.variant, data.zone].filter(Boolean).join(' · ')
    }
    events.push(entry)
    showEntry(entry)
    return
  }
  if (typeof data?.type !== 'string' && topic !== 'sim/inject/ack') return
  if (topic === 'sim/inject/ack') {
    if (data.spec?.type === 'valve_offline') pending = false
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
  if (data.type === 'run_end') {
    idle('Simulation ended')
    display()
  }
})
