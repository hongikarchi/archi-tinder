import ps from '../TasteStartPage.module.css'

function SendIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <line x1="5" y1="12" x2="19" y2="12" />
      <polyline points="12 5 19 12 12 19" />
    </svg>
  )
}

export default function Composer({ value, onChange, onSubmit, disabled, placeholder, rows, sendLabel }) {
  const canSend = !disabled && value.trim().length > 0
  return (
    <div className={ps.composer}>
      <textarea
        className={ps.textarea}
        value={value}
        rows={rows}
        maxLength={500}
        placeholder={placeholder}
        disabled={disabled}
        onChange={e => onChange(e.target.value)}
        onKeyDown={e => {
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault()
            if (canSend) onSubmit()
          }
        }}
        style={{ maxHeight: 96 }}
      />
      <button type="button" className={ps.sendBtn} disabled={!canSend} onClick={onSubmit} aria-label={sendLabel}>
        <SendIcon />
      </button>
    </div>
  )
}
