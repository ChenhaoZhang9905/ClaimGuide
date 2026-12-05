import client from './client'

export interface PendingKnowledgeItem {
  id: string
  question: string
  confidence: number
  status: 'pending' | 'resolved' | 'dismissed'
  policy_id?: string | null
  product_name?: string | null
  created_at?: string | null
  answer?: string | null
  resolved_at?: string | null
  knowledge_chunk_id?: string | null
}

export interface PendingKnowledgeList {
  items: PendingKnowledgeItem[]
  total: number
}

export const knowledgeApi = {
  listPending(status: string = 'pending', limit: number = 50) {
    return client
      .get<PendingKnowledgeList>('/knowledge/pending', { params: { status, limit } })
      .then(r => r.data)
  },

  resolve(id: string, action: 'resolved' | 'dismissed', answer?: string) {
    return client
      .post(`/knowledge/pending/${id}/resolve`, { action, answer })
      .then(r => r.data)
  },
}
