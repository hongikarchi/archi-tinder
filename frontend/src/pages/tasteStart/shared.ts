export const CARD_W = 'min(280px, calc(100vw - 110px))'

// Cap card height on short viewports so a whole round (bubble + chips + deck + CTA)
// fits above the fixed composer: 38dvh = 321px on a 844px screen, 380px cap above ~1000px.
export const CARD_MAX_H = 'min(380px, 38dvh)'

export function tagLabel(tag, language) {
  return (language === 'en' ? tag.label_en || tag.label_ko : tag.label_ko || tag.label_en) || String(tag.value)
}

export function loadRounds(key) {
  try {
    const raw = sessionStorage.getItem(key)
    if (raw) {
      const parsed = JSON.parse(raw)
      if (Array.isArray(parsed)) return parsed
    }
  } catch { /* ignore */ }
  return []
}
