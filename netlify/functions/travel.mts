export {default} from '../travel.mjs'
export const config = {
  path: '/api/travel',
  rateLimit: {action: 'rate_limit', aggregateBy: ['ip', 'domain'], windowSize: 60, windowLimit: 10}
}
