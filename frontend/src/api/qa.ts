import client from './client'

export interface ChatRequest {
  session_id: string
  policy_id?: string | null
  message: string
  enable_web_search?: boolean
}

export interface ChatResponse {
  session_id: string
  answer: string
  answer_mode: 'rag' | 'llm_direct' | 'web_augmented' | 'general'
  confidence: number
  sources: string[]
  fallback_used: boolean
}

export interface HistoryResponse {
  session_id: string
  messages: Array<{ role: string; content: string; created_at: string }>
  summary: string | null
  total_turns: number
}

export interface PolicyItem {
  policy_id: string
  policy_no: string
  product_name: string
  insurance_type: string
}

export const qaApi = {
  chat: (data: ChatRequest) =>
    client.post<ChatResponse>('/qa/chat', data),

  getHistory: (sessionId: string) =>
    client.get<HistoryResponse>(`/qa/sessions/${sessionId}/history`),

  listPolicies: () =>
    client.get<{ items: PolicyItem[]; total: number }>('/claims/policies'),
}
