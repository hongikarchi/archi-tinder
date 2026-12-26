/* ── WebP converter ─────────────────────────────────────────────────────── */

/**
 * Converts a file to WebP blob.
 * Modern browsers (Chrome 81+/Firefox 77+/Safari 13.1+) auto-apply EXIF
 * orientation when decoding <img> — naturalWidth/naturalHeight and
 * drawImage() already return correctly-oriented pixels, so no manual EXIF
 * transform is needed (or wanted — doing it manually here would double-rotate).
 * Returns the WebP blob.
 */
export async function convertToWebP(file, t) {
  const img = new Image()
  const srcUrl = URL.createObjectURL(file)
  img.src = srcUrl
  try {
    await new Promise((resolve, reject) => {
      img.onload = resolve
      img.onerror = () => reject(new Error(t('uploadWork.error.imageLoadFailed')))
    })

    const MAX = 2400
    let w = img.naturalWidth
    let h = img.naturalHeight
    if (w > MAX || h > MAX) {
      const ratio = Math.min(MAX / w, MAX / h)
      w = Math.round(w * ratio)
      h = Math.round(h * ratio)
    }

    const canvas = document.createElement('canvas')
    const ctx = canvas.getContext('2d')
    canvas.width = w
    canvas.height = h
    ctx.drawImage(img, 0, 0, w, h)

    return canvasToBlob(canvas)
  } finally {
    URL.revokeObjectURL(srcUrl)
  }
}

/* ── Edit apply ─────────────────────────────────────────────────────────── */

/**
 * Draws `blob` onto a fresh canvas with `rotation` (0/90/180/270) baked in.
 * Dimensions are swapped for 90/270 so the output canvas always matches what
 * the rotated image visually looks like. Shared by the edit-modal preview
 * regenerator and applyEditToBlob so both use identical rotation math.
 */
export async function drawRotatedCanvas(blob, rotation) {
  const srcUrl = URL.createObjectURL(blob)
  const img = new Image()
  img.src = srcUrl
  try {
    await new Promise((resolve, reject) => {
      img.onload = resolve
      img.onerror = reject
    })

    const srcW = img.naturalWidth
    const srcH = img.naturalHeight
    const rad = (rotation * Math.PI) / 180
    const swapDims = rotation === 90 || rotation === 270
    const outW = swapDims ? srcH : srcW
    const outH = swapDims ? srcW : srcH

    const canvas = document.createElement('canvas')
    canvas.width = outW
    canvas.height = outH
    const ctx = canvas.getContext('2d')
    ctx.translate(outW / 2, outH / 2)
    ctx.rotate(rad)
    ctx.drawImage(img, -srcW / 2, -srcH / 2)

    return canvas
  } finally {
    URL.revokeObjectURL(srcUrl)
  }
}

/**
 * Converts a canvas to a blob, preferring WebP and falling back to JPEG.
 * Rejects if both encodings fail (never resolves with a null blob).
 */
export function canvasToBlob(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise<Blob>((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) {
        resolve(blob)
        return
      }
      // Fallback to JPEG if WebP fails
      canvas.toBlob((jpegBlob) => {
        if (jpegBlob) {
          resolve(jpegBlob)
        } else {
          reject(new Error('Canvas encoding failed'))
        }
      }, 'image/jpeg', 0.85)
    }, 'image/webp', 0.85)
  })
}

/**
 * Applies rotation + percent-crop to originalBlob.
 * `percentCrop` is a react-image-crop PercentCrop ({ unit: '%', x, y, width, height })
 * or undefined/empty for "no crop". Rotation is baked in first (from the
 * original, for quality), then the crop rect is extracted from the rotated
 * canvas — this matches what the user sees in the edit modal, where crop
 * always operates on an already-rotated preview.
 * Returns { blob, previewUrl } for the edited image.
 */
export async function applyEditToBlob(originalBlob, percentCrop, rotation) {
  // Step 1: rotate the original at full quality
  const rotatedCanvas = await drawRotatedCanvas(originalBlob, rotation)

  // Step 2: no crop (or a degenerate crop) → use the rotated canvas as-is
  if (!percentCrop || !percentCrop.width || !percentCrop.height) {
    const blob = await canvasToBlob(rotatedCanvas)
    return { blob, previewUrl: URL.createObjectURL(blob) }
  }

  const rw = rotatedCanvas.width
  const rh = rotatedCanvas.height
  const cropX = Math.max(0, Math.round((percentCrop.x / 100) * rw))
  const cropY = Math.max(0, Math.round((percentCrop.y / 100) * rh))
  let cropW = Math.round((percentCrop.width / 100) * rw)
  let cropH = Math.round((percentCrop.height / 100) * rh)
  // Clamp so the rect never overflows the canvas and is never zero-sized
  // (percent rounding can otherwise produce a degenerate drawImage/toBlob call)
  cropW = Math.max(1, Math.min(cropW, rw - cropX))
  cropH = Math.max(1, Math.min(cropH, rh - cropY))

  const outCanvas = document.createElement('canvas')
  outCanvas.width = cropW
  outCanvas.height = cropH
  const outCtx = outCanvas.getContext('2d')
  outCtx.drawImage(
    rotatedCanvas,
    cropX, cropY, cropW, cropH,
    0, 0, cropW, cropH
  )

  const blob = await canvasToBlob(outCanvas)
  return { blob, previewUrl: URL.createObjectURL(blob) }
}
