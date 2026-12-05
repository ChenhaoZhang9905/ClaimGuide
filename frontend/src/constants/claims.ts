export const CLAIM_TYPE_LABELS: Record<string, string> = {
  auto: '车险',
  accident: '意外险',
  property: '家财险',
  general: '综合',
}

export const CLAIM_TYPE_OPTIONS = [
  { value: 'auto', label: '车险' },
  { value: 'accident', label: '意外险' },
  { value: 'property', label: '家财险' },
]

export const DECISION_LABELS: Record<string, string> = {
  pay: '赔付',
  partial_pay: '部分赔付',
  reject: '拒赔',
  supplement: '补件',
  investigate: '转调查',
}

export const DECISION_TAG_TYPES: Record<string, 'success' | 'warning' | 'danger' | 'info' | 'primary'> = {
  pay: 'success',
  partial_pay: 'warning',
  reject: 'danger',
  supplement: 'info',
  investigate: 'primary',
}

export const RECOMMENDATION_LABELS: Record<string, string> = {
  pay: '建议赔付',
  partial_pay: '建议部分赔付',
  reject: '建议拒赔',
  supplement: '建议补件',
  investigate: '建议转调查',
}

export const STATUS_LABELS: Record<string, string> = {
  processing: '处理中',
  pending_review: '待人工确认',
  published: '已发布',
  failed: '处理失败',
}

export function claimTypeLabel(type?: string): string {
  if (!type) return '—'
  return CLAIM_TYPE_LABELS[type] ?? type
}
