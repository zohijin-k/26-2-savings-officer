import test from 'node:test'
import assert from 'node:assert/strict'
import { ocrFieldCaution, sourceReviewStatus } from '../src/pages/officer/ocr-field-caution.ts'

test('visibility reasons stay explicit even for historical high-confidence rows', () => {
  assert.match(ocrFieldCaution('FIXTURE_DISABLED / TEXT_NOT_SHOWN:2', 0.99)!, /원본 화면에서 보이지 않는 글자/)
  assert.match(ocrFieldCaution('TEXT_SHOWN_UNCHECKED:PAGE_LIMIT', 1)!, /확인하지 못/)
  assert.match(ocrFieldCaution('TEXT_NOT_SHOWN:1', 0.4)!, /미확인 보조값/)
})

test('ordinary read results and unrelated diagnostic substrings are not visibility warnings', () => {
  assert.equal(ocrFieldCaution('', 0.99), null)
  assert.equal(ocrFieldCaution(null, 0.85), null)
  assert.equal(ocrFieldCaution('NOT_TEXT_NOT_SHOWN:1', 0.9), null)
  assert.match(ocrFieldCaution('', 0.4)!, /판독이 불확실/)
  assert.match(ocrFieldCaution('', Number.NaN)!, /미확인 보조값/)
})


test('D10-b text trust is distinct from OCR confidence', () => {
  assert.match(ocrFieldCaution('PDF_TEXT_UNVERIFIED', 0.99)!, /미확인 보조값/)
  assert.match(ocrFieldCaution('RENDER_RETRY:X / PDF_TEXT_UNVERIFIED:UNCHECKED', 1)!, /원본에서 직접 확인/)
  assert.equal(ocrFieldCaution('NOT_PDF_TEXT_UNVERIFIED', 0.99), null)
})


test('unverified historical PASS is pending in the UI while independent FAIL stays FAIL', () => {
  const stored = { status: 'PASS' as const, reason: 'PDF_TEXT_UNVERIFIED:PROVENANCE_MISSING', confidence: 0.99 }
  assert.equal(sourceReviewStatus(stored.status, stored.reason, stored.confidence), 'NEEDS_REVIEW')
  assert.equal(stored.status, 'PASS')
  assert.equal(sourceReviewStatus('FAIL', stored.reason, 0.99), 'FAIL')
  assert.equal(sourceReviewStatus('PASS', '', 0.99), 'PASS')
  assert.equal(sourceReviewStatus(null, stored.reason, 0.99), null)
})
