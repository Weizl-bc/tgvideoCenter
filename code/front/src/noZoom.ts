export function installNoZoom(target: Document = document) {
  const preventGesture = (event: Event) => {
    event.preventDefault()
  }
  const preventPinch = (event: TouchEvent) => {
    if (event.touches.length > 1) event.preventDefault()
  }
  target.addEventListener('gesturestart', preventGesture, { passive: false })
  target.addEventListener('gesturechange', preventGesture, { passive: false })
  target.addEventListener('gestureend', preventGesture, { passive: false })
  target.addEventListener('touchmove', preventPinch, { passive: false })
  return () => {
    target.removeEventListener('gesturestart', preventGesture)
    target.removeEventListener('gesturechange', preventGesture)
    target.removeEventListener('gestureend', preventGesture)
    target.removeEventListener('touchmove', preventPinch)
  }
}
