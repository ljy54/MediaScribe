import http from 'k6/http'
import { check, sleep } from 'k6'
import { Counter, Trend } from 'k6/metrics'

const base = (__ENV.LOAD_URL || 'http://localhost:4132').replace(/\/$/, '')
const mediaPath = __ENV.LOAD_MEDIA
if (!mediaPath || !__ENV.LOAD_EMAIL || !__ENV.LOAD_PASSWORD) {
    throw new Error('Set LOAD_MEDIA, LOAD_EMAIL and LOAD_PASSWORD for the isolated load-test account.')
}

const sample = open(mediaPath, 'b')
const filename = mediaPath.split(/[\\/]/).pop()
const timeout = Number(__ENV.LOAD_MAX_WAIT_SECONDS || 240)
if (!Number.isInteger(timeout) || timeout < 10 || timeout > 720) {
    throw new Error('LOAD_MAX_WAIT_SECONDS must be an integer from 10 to 720.')
}

const completed = new Counter('successful_jobs')
const endToEnd = new Trend('job_end_to_end_ms', true)

export const options = {
    scenarios: {
        concurrent_media_jobs: {
            executor: 'per-vu-iterations',
            vus: 10,
            iterations: 1,
            maxDuration: `${timeout + 45}s`,
        },
    },
    thresholds: {
        checks: ['rate==1'],
        http_req_failed: ['rate==0'],
        'http_req_duration{kind:read}': ['p(95)<500'],
        successful_jobs: ['count==10'],
    },
}

export function setup() {
    const ready = http.get(base + '/readyz')
    if (!check(ready, { 'deployment answers readiness': response => response.status === 200 })) {
        throw new Error('Target is not ready.')
    }
    const login = http.post(base + '/api/v1/auth/login', JSON.stringify({
        email: __ENV.LOAD_EMAIL,
        password: __ENV.LOAD_PASSWORD,
    }), { headers: { 'Content-Type': 'application/json' } })
    const passed = check(login, { 'load account authenticated': response => response.status === 200 })
    const cookie = login.cookies.ms_access && login.cookies.ms_access[0]
    if (!passed || !cookie) throw new Error('Authentication failed for the load-test account.')
    const team = __ENV.LOAD_TEAM_ID || login.json().teams[0].id
    return { cookie: cookie.value, team }
}

function params(context, kind = 'write', json = false) {
    return {
        tags: { kind },
        headers: {
            Cookie: `ms_access=${context.cookie}`,
            'X-Team-ID': context.team,
            ...(json ? { 'Content-Type': 'application/json' } : {}),
        },
    }
}

export default function (context) {
    const started = Date.now()
    const file = http.file(sample, filename, __ENV.LOAD_MIME || 'audio/wav')
    const upload = http.post(base + '/api/v1/assets', { file }, params(context))
    if (!check(upload, { 'one media asset uploaded': response => response.status === 201 })) return
    const body = JSON.stringify({ asset_id: upload.json().id, type: 'TRANSCRIBE', language: __ENV.LOAD_LANGUAGE || 'zh' })
    const job = http.post(base + '/api/v1/jobs', body, params(context, 'write', true))
    if (!check(job, { 'job queued': response => response.status === 202 })) return
    const id = job.json().id
    const duplicate = http.post(base + '/api/v1/jobs', body, params(context, 'write', true))
    if (!check(duplicate, { 'submission retry returns same job': response => response.status === 200 && response.json().id === id })) return
    const endpoint = base + '/api/v1/jobs/' + id
    let done = false
    while (Date.now() - started < timeout * 1000) {
        const listing = http.get(base + '/api/v1/jobs?limit=10', params(context, 'read'))
        if (!check(listing, { 'job list query succeeds': response => response.status === 200 })) return
        const detail = http.get(endpoint, params(context, 'read'))
        if (!check(detail, { 'job detail query succeeds': response => response.status === 200 })) return
        const state = detail.json()
        if (state.status === 'DONE') {
            done = true
            break
        }
        if (state.status === 'FAILED' || state.status === 'CANCELED') break
        sleep(1)
    }
    if (!check(done, { 'job completed successfully': value => value })) return
    const results = http.get(endpoint + '/segments?limit=1', params(context, 'read'))
    if (check(results, {
        'completed job contains transcript segments': response => response.status === 200 && response.json().total > 0,
    })) {
        completed.add(1)
        endToEnd.add(Date.now() - started)
    }
}
