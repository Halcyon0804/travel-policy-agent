// The public site uses the exact demo clauses exported from policy.sample().
import clauses from './clauses.json' with { type: 'json' }

const pick = (str, options) => (options.includes(str) ? str : null)
const asDate = (stamp) =>
  typeof stamp === 'string' &&
  /^20\d\d-\d\d-\d\d$/.test(stamp) &&
  !Number.isNaN(Date.parse(stamp)) &&
  new Date(stamp).toISOString().slice(0, 10) === stamp
    ? stamp
    : null
const format = (cents) => (cents / 100).toFixed(2)

export function parameters(data = {}) {
  const expense = String(data.expense ?? '')
  return {
    city: pick(data.city, ['北京', '郑州', '武汉']),
    role: pick(data.role, ['专员', '经理']),
    fee: pick(data.fee, ['住宿', '交通']),
    day: asDate(data.day),
    days: Number.isInteger(data.days) && data.days >= 1 && data.days <= 31 ? data.days : null,
    expense: /^\d{1,7}(?:\.\d{1,2})?$/.test(expense) ? expense : null,
    intent: pick(data.intent, ['budget', 'limit', 'expense', 'conversation']),
  }
}

function lookup(s, day, fee) {
  const version = clauses.reduce(
    (latest, r) => (r.version <= day && r.version > latest ? r.version : latest),
    '',
  )
  const clause = clauses.find(
    (r) => r.version === version && r.city === s.city && r.role === s.role && r.fee === fee,
  )
  if (!clause) return null
  return { ...clause, day, citation: clause.version + '/p' + clause.page + '@' + clause.start }
}

export function calculate(raw) {
  const slots = parameters(raw)
  const { city, day, role, days, fee, intent, expense } = slots
  const incomplete = { slots, verified: false, trip: {}, evidence: null }
  if (!intent || intent === 'conversation')
    return { ...incomplete, reason: '按用户问题直接回答或引导补充条件' }
  const required = {
    城市: city,
    职级: role,
    日期: day,
    ...(intent === 'budget' ? { '天数（1至31天）': days } : { 费用类型: fee }),
    ...(intent === 'expense' ? { 实际支出: expense } : {}),
  }
  const missing = Object.keys(required).filter((k) => !required[k])
  if (missing.length) return { ...incomplete, reason: '请补充或核对' + missing.join('、') }
  const absent = { ...incomplete, reason: '出差日期缺少有效版本，暂不能核算。' }
  if (intent !== 'budget') {
    const evidence = lookup(slots, day, fee)
    if (!evidence) return absent
    let verdict = ''
    if (intent === 'expense') {
      const [whole, fraction = ''] = expense.split('.')
      const diff = Number(whole) * 100 + Number(fraction.padEnd(2, '0')) - evidence.amount * 100
      verdict =
        diff > 0
          ? '超出限额 ' + format(diff) + ' 元'
          : diff === 0
            ? '刚好达到限额'
            : '未超标，剩余 ' + format(-diff) + ' 元'
    } else slots.expense = null
    return { slots, verified: true, trip: {}, evidence, verdict }
  }
  slots.expense = null
  const lines = []
  for (let i = 0; i < days; i++) {
    const stamp = new Date(Date.parse(day) + 86400000 * i).toISOString().slice(0, 10)
    for (const type of i === days - 1 ? ['交通'] : ['住宿', '交通']) {
      const line = lookup(slots, stamp, type)
      if (!line) return absent
      lines.push(line)
    }
  }
  const options = (days > 1 ? ['标准上限', '节约目标'] : ['标准上限']).map((name, index) => {
    const lodging = lines
      .filter((r) => r.fee === '住宿')
      .reduce((sum, r) => sum + (index ? Math.floor((r.amount * 4) / 5) : r.amount), 0)
    const transit = lines.filter((r) => r.fee === '交通').reduce((sum, r) => sum + r.amount, 0)
    return { name, lodging, transit, total: lodging + transit }
  })
  return { slots, verified: true, evidence: null, trip: { days, lines, options } }
}

export function evidenceSummary(result) {
  if (!result.trip.options) return result
  const { slots, trip } = result
  const groups = new Map()
  for (const { version, text } of trip.lines) {
    const key = version + ' 生效 ' + text
    groups.set(key, (groups.get(key) || 0) + 1)
  }
  return { slots, 标准及目标: trip.options, 适用条款及天数: Array.from(groups) }
}

// State the applicable rates explicitly so the language model cannot apply a single
// day's limit to an itinerary spanning multiple policy versions.
export function budgetSummary(result) {
  const { slots, trip } = result
  if (!trip.options) return ''
  const [standard, lean] = trip.options
  const lines = [
    slots.city +
      ' ' +
      trip.days +
      ' 天' +
      (trip.days > 1 ? ' ' + (trip.days - 1) + ' 晚' : '当天往返') +
      '，预算上限 ' +
      standard.total.toLocaleString('zh-CN') +
      ' 元。住宿 ' +
      standard.lodging +
      ' 元，市内交通 ' +
      standard.transit +
      ' 元。',
  ]
  for (const fee of ['住宿', '交通']) {
    const rows = trip.lines.filter((r) => r.fee === fee)
    const change = rows.find((r) => r.amount !== rows[0].amount)
    if (change)
      lines.push(
        change.day.slice(5).replace('-', ' 月 ') +
          ' 日起，' +
          (fee === '交通' ? '市内交通' : '住宿') +
          '限额从 ' +
          rows[0].amount +
          ' 元调至 ' +
          change.amount +
          ' 元。',
      )
  }
  if (lean) lines.push('节约目标 ' + lean.total.toLocaleString('zh-CN') + ' 元。')
  return lines.join('')
}

export function supported(text, result) {
  if (!result.verified) return !/\d(?:[.,\d]*)\s*元/.test(text)
  const facts = JSON.stringify(evidenceSummary(result)).replaceAll(',', ' ')
  const valid = new Set((facts.match(/\d+(?:\.\d+)?/g) || []).map(Number))
  if (result.trip.options) valid.add(result.trip.options[0].total - result.trip.options.at(-1).total)
  return [...text.replace(/,(?=\d{3})/g, '').matchAll(/(\d+(?:\.\d+)?)\s*元/g)].every((m) =>
    valid.has(Number(m[1])),
  )
}
