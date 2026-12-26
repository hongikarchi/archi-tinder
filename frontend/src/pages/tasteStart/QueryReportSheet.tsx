import { useState } from 'react'
import Modal from '../../components/Modal.tsx'
import fb from '../../components/TasteFeedback.module.css'
import { tagKey } from '../../utils/tasteStart.ts'
import { tagLabel } from './shared.ts'
import ps from '../TasteStartPage.module.css'

export default function QueryReportSheet({ round, language, t, onClose, onSubmit, onCancel }) {
  const prev = round.queryReport || null
  const [picked, setPicked] = useState(() => (prev?.tags || []).map(tagKey))
  const [text, setText] = useState(prev?.text || '')
  const [sending, setSending] = useState(false)
  const allTags = round.tags
  const canSend = (picked.length > 0 || text.trim().length > 0) && !sending

  async function run(fn) {
    setSending(true)
    try { await fn() } finally { setSending(false) }
  }
  function send() {
    return run(() => onSubmit({
      tags: allTags.filter(tg => picked.includes(tagKey(tg))).map(tg => ({ axis: tg.axis, value: tg.value })),
      text: text.trim(),
    }))
  }

  return (
    <Modal open onClose={onClose} title={t('search.tasteQueryLink')} closeLabel={t('search.tasteReportClose')} zIndex={400} portal>
      <p className={fb.sheetSub}>{prev ? t('search.tasteQuerySubPrev') : t('search.tasteQuerySub')}</p>
      <div className={fb.sheetLabel}>{t('search.tasteQueryWrongTags')}</div>
      <div className={fb.pick}>
        {allTags.map(tg => {
          const k = tagKey(tg)
          const on = picked.includes(k)
          return (
            <button
              key={k} type="button" aria-pressed={on}
              className={`${fb.spk} ${on ? fb.spkSel : ''}`}
              onClick={() => setPicked(on ? picked.filter(x => x !== k) : [...picked, k])}
            >{tg.polarity === 'exclude' ? '− ' : ''}{tagLabel(tg, language)}</button>
          )
        })}
      </div>
      <div className={fb.sheetLabel}>{t('search.tasteQueryMissing')}</div>
      <textarea
        className={fb.sheetTextarea} value={text} maxLength={500}
        placeholder={t('search.tasteQueryPlaceholder')}
        onChange={e => setText(e.target.value)}
      />
      <div className={fb.sheetRow}>
        {prev ? (
          <button type="button" className={ps.ctaSecondary} disabled={sending} onClick={() => run(onCancel)}>
            {t('search.tasteReportCancel')}
          </button>
        ) : (
          <button type="button" className={ps.ctaSecondary} onClick={onClose}>
            {t('search.tasteReportClose')}
          </button>
        )}
        <button type="button" className={ps.ctaPrimary} disabled={!canSend} onClick={send}>
          {prev ? t('search.tasteReportEdit') : t('search.tasteQuerySend')}
        </button>
      </div>
    </Modal>
  )
}
