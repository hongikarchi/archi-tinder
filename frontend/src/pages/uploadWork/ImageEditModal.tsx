import ReactCrop from 'react-image-crop'
import 'react-image-crop/dist/ReactCrop.css'
import s from '../UploadWorkPage.module.css'

export default function ImageEditModal({ editTarget, crop, setCrop, rotateBy, closeEdit, applyEdit, uploadState, errorMsg, t }) {
  return (
    <div className={s.editModal} role="dialog" aria-modal="true" aria-label={t('uploadWork.edit.title')}>
      <div className={s.editModalCard}>
        <div className={s.editModalHeader}>
          <span className={s.editModalTitle}>{t('uploadWork.edit.title')}</span>
        </div>

        <div className={s.editCropArea}>
          <ReactCrop
            crop={crop}
            onChange={(_pixelCrop, percentCrop) => setCrop(percentCrop)}
            aspect={undefined}
          >
            <img
              src={editTarget.previewUrl}
              alt={t('uploadWork.edit.title')}
              style={{
                maxWidth: '100%',
                maxHeight: '55vh',
                display: 'block',
              }}
            />
          </ReactCrop>
        </div>

        <div className={s.editToolbar}>
          <button
            type="button"
            className={s.editToolBtn}
            onClick={() => rotateBy(-90)}
            aria-label={t('uploadWork.edit.rotateLeft')}
            disabled={uploadState === 'converting'}
          >
            ↺ {t('uploadWork.edit.rotateLeft')}
          </button>
          <button
            type="button"
            className={s.editToolBtn}
            onClick={() => rotateBy(90)}
            aria-label={t('uploadWork.edit.rotateRight')}
            disabled={uploadState === 'converting'}
          >
            ↻ {t('uploadWork.edit.rotateRight')}
          </button>
        </div>

        {/* Error message — the form-level one is covered by this modal (z-index 100) */}
        {errorMsg && (
          <div className={s.errorMsg} role="alert">
            {errorMsg}
          </div>
        )}

        <div className={s.editActions}>
          <button
            type="button"
            className={s.editCancelBtn}
            onClick={closeEdit}
          >
            {t('uploadWork.edit.cancel')}
          </button>
          <button
            type="button"
            className={s.editApplyBtn}
            onClick={applyEdit}
            disabled={uploadState === 'converting'}
          >
            {t('uploadWork.edit.apply')}
          </button>
        </div>
      </div>
    </div>
  )
}
