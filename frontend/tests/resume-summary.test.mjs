import assert from 'node:assert/strict'
import test from 'node:test'
import { resumeSummaryState } from '../src/resume-summary.js'

test('PDF summary status does not depend on legacy OCR state', () => {
  for (const resume_status of ['uploaded', 'ok', 'failed', 'queued']) {
    const person = { resume_status, resume_file: 'cv.pdf' }
    assert.equal(resumeSummaryState(person).text, '待总结')
    assert.deepEqual(resumeSummaryState({ ...person, resume_summary_status: 'pending' }),
      { text: '总结中', type: 'primary' })
    assert.equal(resumeSummaryState({ ...person, resume_summary_status: 'ok' }).text, '已总结')
    assert.equal(resumeSummaryState({ ...person, resume_summary_status: 'failed' }).text, '总结失败')
  }
  assert.equal(resumeSummaryState({}).text, '未上传')
})
