/** The two bottom toasts of App: swipe error and global message. */
export default function AppToasts({ swipeError, globalToast, pathname }) {
  return (
    <>
      {swipeError && (
        <div style={{
          position: 'fixed', bottom: 'var(--tabbar-clearance)', left: '50%', transform: 'translateX(-50%)',
          background: 'rgba(220, 38, 38, 0.92)', color: '#fff', padding: '10px 20px',
          borderRadius: 8, fontSize: 14, fontWeight: 500, zIndex: 9999,
          pointerEvents: 'none', boxShadow: '0 4px 12px rgba(0,0,0,0.3)',
        }}>
          {swipeError}
        </div>
      )}

      {globalToast && (
        <div style={{
          position: 'fixed',
          bottom: pathname === '/search' ? 'calc(var(--tabbar-clearance) + 76px)' : 'var(--tabbar-clearance)',
          left: '50%',
          transform: 'translateX(-50%)',
          background: 'color-mix(in srgb, var(--color-surface, #F6F8FA) 72%, transparent)',
          backdropFilter: 'blur(12px)',
          WebkitBackdropFilter: 'blur(12px)',
          border: globalToast.type === 'success'
            ? '1px solid var(--accent-2, #8250DF)'
            : globalToast.type === 'error'
              ? '1px solid var(--color-destructive, #D73A49)'
              : '1px solid var(--color-border, rgba(0,0,0,0.08))',
          borderRadius: 999,
          padding: '10px 16px',
          fontSize: 14,
          fontWeight: 500,
          color: 'var(--color-text, #1F2328)',
          zIndex: 9998,
          pointerEvents: 'none',
          whiteSpace: 'nowrap',
          boxShadow: '0 4px 12px rgba(0,0,0,0.12)',
        }}>
          {globalToast.message}
        </div>
      )}
    </>
  )
}
