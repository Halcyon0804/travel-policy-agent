import assert from 'node:assert/strict'
import { budgetSummary, calculate, supported } from './rules.mjs'
const trip = { city: '北京', role: '专员', day: '2026-09-30', days: 3, intent: 'budget' }
const a = calculate(trip)
assert.equal(a.trip.options[0].total, 1075)
assert.equal(a.trip.options[1].total, 931)
assert.match(budgetSummary(a), /350 元调至 370 元/)
assert.match(budgetSummary(a), /105 元调至 125 元/)
assert.doesNotMatch(budgetSummary(calculate({ ...trip, days: 2 })), /调至 370 元/)
assert.equal(a.trip.lines[0].version, '2026-01-01')
assert.equal(a.trip.lines[2].version, '2026-10-01')
assert.equal(calculate({ ...trip, days: 2 }).trip.options[0].total, 580)
assert.equal(calculate({ ...trip, days: 1 }).trip.options[0].total, 105)
for (const fields of [
  { day: '2025-12-31' },
  { day: '2026-02-30' },
  { days: 32 },
  { days: 0 },
  { days: 1.5 },
  { city: '上海' },
  { role: '总监' },
])
  assert.equal(calculate({ ...trip, ...fields }).verified, false)
const expense = calculate({ ...trip, intent: 'expense', day: '2026-10-01', fee: '住宿', expense: '395.80' })
assert.equal(expense.verdict, '超出限额 25.80 元')
assert.ok(supported('超出25.80元', expense))
assert.ok(!supported('超出25.81元', expense))
assert.ok(!supported('报销900元', calculate({ intent: 'conversation' })))
console.log('Date, eligibility, reference and decimal checks passed')
