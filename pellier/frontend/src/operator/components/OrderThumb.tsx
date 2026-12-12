/**
 * An order's product photo, or its initial when there is no photo or it fails
 * to load, so a missing image reads as intentional rather than broken.
 */
import React, { useState } from 'react'
import { imageSrc } from '../../utils/assetPath'

interface Props {
  src: string
  name: string
  size?: 'sm' | 'lg'
}

const OrderThumb: React.FC<Props> = ({ src, name, size = 'sm' }) => {
  const [failed, setFailed] = useState(false)
  const resolved = imageSrc(src)
  if (!resolved || failed) {
    return <span className="op-thumb-fallback" data-size={size} aria-hidden="true">{name.slice(0, 1).toUpperCase()}</span>
  }
  return (
    <img
      src={resolved}
      alt=""
      aria-hidden="true"
      className="op-thumb"
      data-size={size}
      loading="lazy"
      decoding="async"
      onError={() => setFailed(true)}
    />
  )
}

export default OrderThumb
