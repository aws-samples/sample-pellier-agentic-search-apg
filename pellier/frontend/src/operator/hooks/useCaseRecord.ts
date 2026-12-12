/**
 * The client's record, read beside a review for what the review itself does
 * not carry: the original ticket and each order's return state.
 *
 * A failed read is not a failed review. The page shows what the review holds
 * and says less about the case until the record arrives.
 */
import { useEffect, useState } from 'react'
import { fetchClientRecord, type OperatorClientRecord } from '../../services/operator'

export function useCaseRecord(customerId: string | null): OperatorClientRecord | null {
  const [record, setRecord] = useState<OperatorClientRecord | null>(null)
  useEffect(() => {
    if (!customerId) return undefined
    let active = true
    setRecord(null)
    fetchClientRecord(customerId)
      .then(data => { if (active) setRecord(data) })
      .catch(() => { if (active) setRecord(null) })
    return () => { active = false }
  }, [customerId])
  return record
}
