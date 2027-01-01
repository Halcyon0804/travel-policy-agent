import { dialog, input, MODEL, fail, problem } from './llm.mjs'
import { budgetSummary, calculate, evidenceSummary, parameters, supported } from './rules.mjs'

const parse = `你是行程簿的语义解析器。从当前问题和历史提取完整的最新查询条件，返回 JSON 对象。
字段 intent 为 budget(多日/单日预算、行程复算、行程节约)、limit(某类费用限额)、expense(实际支出是否超标)、conversation(其他或普通聊天)；
city 仅北京/武汉/郑州，role 仅专员/经理，fee 为住宿或交通(仅市内)，day 形如2026-09-30，days为天数整数，expense为单日实际支出数字。未知字段用null。缺少年份的明确月日按演示年2026年。当天往返算1天。修改条件、解释上轮、切换城市时沿用上轮其余已知值，保留原任务类型；新问题优先，不得沿用无关开销。切换费用类型不继承实际支出。用户没有提到的日期和职级不能猜。新城市或新职级不支持时令对应字段为空，不得替换或沿用。无关对话、打招呼或制度覆盖范围问题用conversation。`
const respond = `你是行程簿差旅助手。可自由交流出差规划、行程取舍、核算方法、制度说明和系统实现。只用给定演示制度，地点北京、武汉、郑州，职级专员或经理，费用为住宿、市内交通，首版2026年1月1日，第二版10月1日。仅回复简明中文纯文本，不用Markdown。先回答用户真正关心的问题。最多160字。
若有服务端核算结果，金额、是否超标、原文必须和本轮结果一致。住宿按晚，末日不计，交通按天，节约目标为住宿每晚限额的八成向下取整，交通不变，不含城际交通。只用返回的数字，不估价。没有核算依据时不报金额，优先追问缺失字段。不得冒充真实公司政策。问候时友好回应，超出业务范围时简短说明能做什么。`

export default async function handle(req) {
  try {
    const { message, state, history } = await input(req)
    const before = parameters(state || {})
    const ai = dialog(req, message, history)
    const start = Date.now()
    const slots = await ai.extract(parse, { 上次查询: before })
    const routed = Date.now()
    const result = calculate(slots)
    const priced = Date.now()
    const summary = budgetSummary(result)
    const instruction = summary
      ? respond +
        ' 预算、各项合计、标准调整和节约目标已在界面显示。只写一两句额外的个性化解释，直接回应用户的关注点，不要复述已显示文字，也不要再列金额、日期、天数或做数字运算。'
      : respond
    let answer = await ai.write(instruction, { 核算结果: evidenceSummary(result), 页面已显示: summary })
    const guarded =
      !supported(answer, result) || Boolean(summary && /[0-9０-９]+(?:[，,.][0-9]+)*\s*元/.test(answer))
    if (guarded) {
      if (result.trip.options) answer = '展开每日明细，可查看适用版本及对应的制度原文。'
      else if (result.evidence) answer = result.evidence.text + '。' + (result.verdict || '')
      else
        answer =
          result.reason === '按用户问题直接回答或引导补充条件'
            ? '请提供城市、职级和日期，我可以根据示例制度核对限额。'
            : result.reason
    }
    if (summary) answer = summary + '\n' + answer
    const ms = Date.now() - start
    return Response.json(
      {
        ...result,
        answer,
        guarded,
        model: MODEL,
        engine: 'llm',
        ms,
        state: result.slots.intent === 'conversation' ? before : result.slots,
        trace: [
          { node: 'parse', label: '模型理解本轮需求', ms: routed - start },
          {
            node: 'match',
            label: result.verified ? '按生效日期核算' : '检查适用范围',
            ms: priced - routed,
          },
          { node: 'write', label: '模型组织回答与金额核对', ms: Date.now() - priced },
        ],
      },
      { headers: { 'Cache-Control': 'no-store' } },
    )
  } catch (err) {
    if (err instanceof SyntaxError) return fail('模型未返回有效条件，请换个说法重试。', 422)
    return problem(err)
  }
}
