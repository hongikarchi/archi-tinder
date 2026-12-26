import { useState, useRef } from 'react'
import { drawRotatedCanvas, canvasToBlob, applyEditToBlob } from '../../utils/workImage.ts'

export function useImageEditor({ files, setFiles, setUploadState, setErrorMsg, t }) {
  // Edit modal state
  const [editTarget, setEditTarget] = useState(null) // { id, previewUrl }
  const [crop, setCrop] = useState(undefined)
  const [rotation, setRotation] = useState(0)

  /* ── Edit modal ──────────────────────────────────────────────────────── */
  // Crop always operates on an already-rotated preview (see applyEditToBlob
  // doc comment) — rotate regenerates editTarget.previewUrl from the
  // untouched originalBlob (never from a previously-rotated blob, so repeated
  // rotations don't degrade quality) and resets crop, since the old crop rect
  // no longer lines up with the newly-rotated image.
  const rotateSeqRef = useRef(0)
  // Tracks the rotation actually reflected in editTarget.previewUrl right
  // now — NOT necessarily the latest `rotation` state, since a rotate can be
  // in flight or can fail. rotateBy's catch reverts to this (not to the
  // rotation-before-this-call) so it can never revert to a value the preview
  // never actually showed (e.g. a discarded stale request followed by a
  // failing one).
  const displayedRotationRef = useRef(0)

  function openEdit(fileItem) {
    // Invalidate any in-flight rotate regeneration from a previous modal session
    rotateSeqRef.current++
    const previewUrl = URL.createObjectURL(fileItem.originalBlob)
    setEditTarget({ id: fileItem.id, previewUrl })
    setCrop(undefined)
    setRotation(0)
    displayedRotationRef.current = 0
  }

  function closeEdit() {
    // Invalidate any in-flight rotate regeneration so it can't land on a
    // reopened modal for a different file
    rotateSeqRef.current++
    setEditTarget(prev => {
      if (prev?.previewUrl) {
        URL.revokeObjectURL(prev.previewUrl)
      }
      return null
    })
    setCrop(undefined)
    setRotation(0)
  }

  async function rotateBy(delta) {
    if (!editTarget) return
    const fileItem = files.find(fi => fi.id === editTarget.id)
    if (!fileItem) return

    const nextRotation = (rotation + delta + 360) % 360
    setRotation(nextRotation)
    setCrop(undefined)

    const mySeq = ++rotateSeqRef.current
    try {
      // rotation 0 needs no re-encode — just point back at the original
      const nextPreviewUrl = nextRotation === 0
        ? URL.createObjectURL(fileItem.originalBlob)
        : URL.createObjectURL(await canvasToBlob(await drawRotatedCanvas(fileItem.originalBlob, nextRotation)))

      // Discard stale results if the user rotated again (or closed/reopened
      // the modal) before this resolved
      if (rotateSeqRef.current !== mySeq) {
        URL.revokeObjectURL(nextPreviewUrl)
        return
      }
      setEditTarget(prev => {
        if (!prev) {
          URL.revokeObjectURL(nextPreviewUrl)
          return prev
        }
        URL.revokeObjectURL(prev.previewUrl)
        return { ...prev, previewUrl: nextPreviewUrl }
      })
      displayedRotationRef.current = nextRotation
    } catch (err) {
      if (rotateSeqRef.current !== mySeq) return
      // Regeneration failed — revert to whatever rotation the preview is
      // actually still showing (not necessarily the rotation right before
      // this call, which may itself have been a discarded stale request)
      setRotation(displayedRotationRef.current)
      setErrorMsg(t('uploadWork.error.conversionFailed', { detail: err.message }))
    }
  }

  async function applyEdit() {
    if (!editTarget) return
    const fileItem = files.find(fi => fi.id === editTarget.id)
    if (!fileItem) { closeEdit(); return }

    setUploadState('converting')
    try {
      const { blob, previewUrl } = await applyEditToBlob(fileItem.originalBlob, crop, rotation)
      setFiles(prev => prev.map(fi => {
        if (fi.id !== editTarget.id) return fi
        URL.revokeObjectURL(fi.preview)
        return { ...fi, currentBlob: blob, preview: previewUrl }
      }))
      setUploadState('idle')
    } catch (err) {
      setUploadState('idle')
      setErrorMsg(t('uploadWork.error.conversionFailed', { detail: err.message }))
    }
    closeEdit()
  }

  return { editTarget, crop, setCrop, openEdit, closeEdit, rotateBy, applyEdit }
}
