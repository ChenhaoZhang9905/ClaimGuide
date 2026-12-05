<template>
  <div class="guidance-chat">
    <el-card style="margin-bottom: 16px; padding: 0">
      <StageProgressBar :current="currentStage" />
    </el-card>

    <template v-if="isFinished && report">
      <el-card class="report-card">
        <template #header>
          <span>🧭 理赔引导报告 — {{ report.claim_type_label }}</span>
        </template>

        <el-row :gutter="16" style="margin-bottom: 16px">
          <el-col :span="6" style="text-align: center">
            <div class="overall-score">{{ report.overall_score }}</div>
            <div style="color: #8c8c8c; font-size: 13px">材料准备度（满分 100）</div>
          </el-col>
          <el-col :span="18">
            <div class="report-comment">{{ report.overall_comment }}</div>
            <div class="claim-summary"><b>案情摘要：</b>{{ report.claim_summary }}</div>
          </el-col>
        </el-row>

        <el-row :gutter="16" style="margin-bottom: 16px">
          <el-col :span="12">
            <div class="report-section-title">✅ 已准备就绪</div>
            <ul class="report-list">
              <li v-for="(s, i) in report.strengths" :key="i">{{ s }}</li>
            </ul>
          </el-col>
          <el-col :span="12">
            <div class="report-section-title">🔧 建议尽快补充</div>
            <ul class="report-list">
              <li v-for="(s, i) in report.improvements" :key="i">{{ s }}</li>
            </ul>
          </el-col>
        </el-row>

        <el-divider />
        <div class="report-section-title" style="margin-bottom: 12px">单证核对清单</div>
        <el-table v-if="report.documents.length" :data="report.documents" size="small">
          <el-table-column prop="name" label="单证名称" />
          <el-table-column label="是否必备" width="100">
            <template #default="{ row }">{{ row.required ? '必备' : '可选' }}</template>
          </el-table-column>
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tag :type="docStatusType(row.status)" size="small">
                {{ docStatusLabel(row.status) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="note" label="获取方式 / 说明" />
        </el-table>

        <el-alert
          v-if="report.missing_documents.length"
          type="warning"
          :closable="false"
          style="margin-top: 12px"
          :title="`仍缺失单证：${report.missing_documents.join('、')}`"
        />

        <el-divider />
        <div class="report-section-title" style="margin-bottom: 12px">准备度评分</div>
        <el-row :gutter="12">
          <el-col :span="8" v-for="dim in report.dimensions" :key="dim.dimension" style="margin-bottom: 12px">
            <el-card shadow="never" style="border: 1px solid #f0f0f0">
              <div style="display: flex; justify-content: space-between; align-items: center">
                <span style="font-size: 13px">{{ dim.dimension }}</span>
                <span style="font-size: 18px; font-weight: 700; color: #1677ff">{{ dim.score }}</span>
              </div>
              <el-progress
                :percentage="dim.score"
                :show-text="false"
                :stroke-width="6"
                style="margin-top: 6px"
              />
              <div style="font-size: 12px; color: #8c8c8c; margin-top: 4px">{{ dim.comment }}</div>
            </el-card>
          </el-col>
        </el-row>

        <el-divider />
        <div class="report-section-title" style="margin-bottom: 12px">后续理赔流程</div>
        <el-timeline v-if="report.timeline.length">
          <el-timeline-item
            v-for="(step, i) in report.timeline"
            :key="i"
            :timestamp="step.estimated_days || ''"
            placement="top"
          >
            <div class="timeline-title">{{ step.step }}</div>
            <div class="timeline-desc">{{ step.description }}</div>
          </el-timeline-item>
        </el-timeline>

        <el-row :gutter="16" style="margin-top: 8px">
          <el-col :span="12">
            <div class="report-section-title">⚠️ 风险提示</div>
            <ul class="report-list">
              <li v-for="(r, i) in report.risk_notes" :key="i">{{ r }}</li>
            </ul>
          </el-col>
          <el-col :span="12">
            <div class="report-section-title">🚀 下一步建议</div>
            <div style="font-size: 14px; color: #595959; line-height: 1.8">{{ report.next_step_advice }}</div>
            <div style="margin-top: 12px">
              <el-tag v-for="(t, i) in report.recommended_topics" :key="i" style="margin: 4px">{{ t }}</el-tag>
            </div>
          </el-col>
        </el-row>

        <div style="margin-top: 16px">
          <el-button @click="router.push('/guidance')">返回列表</el-button>
        </div>
      </el-card>
    </template>

    <template v-else>
      <el-card class="chat-card">
        <div class="chat-messages" ref="messagesEl">
          <ChatBubble
            v-for="(msg, i) in messages"
            :key="i"
            :role="msg.role"
          >
            <MarkdownRenderer :content="msg.content" />
          </ChatBubble>
          <ChatBubble v-if="loading && !streamingReply" role="assistant">
            <span style="color: #8c8c8c">思考中...</span>
          </ChatBubble>
        </div>

        <div class="chat-input-area">
          <el-input
            v-model="inputText"
            type="textarea"
            :rows="3"
            placeholder="描述出险经过、损失情况或已准备好的材料，Ctrl+Enter 发送"
            resize="none"
            :disabled="loading || isFinished"
            @keydown.ctrl.enter="sendMessage"
          />

          <div class="input-actions">
            <div style="display: flex; align-items: center; gap: 12px">
              <span style="font-size: 12px; color: #8c8c8c">第 {{ totalTurns }} 轮</span>
              <span v-if="missingDocuments.length" class="missing-hint">
                待补单证 {{ missingDocuments.length }} 项
              </span>
            </div>

            <div style="display: flex; gap: 8px; align-items: center">
              <el-button
                type="danger"
                plain
                size="small"
                :disabled="loading || isFinished"
                @click="endGuidance"
              >
                结束引导
              </el-button>
              <el-button
                type="primary"
                :loading="loading"
                :disabled="!inputText.trim() || isFinished"
                @click="sendMessage"
              >
                发送
              </el-button>
            </div>
          </div>
        </div>
      </el-card>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, nextTick, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import ChatBubble from '@/components/chat/ChatBubble.vue'
import MarkdownRenderer from '@/components/chat/MarkdownRenderer.vue'
import StageProgressBar from '@/components/guidance/StageProgressBar.vue'
import { guidanceApi, type GuidanceReport } from '@/api/guidance'

interface Message { role: 'user' | 'assistant'; content: string }

const route = useRoute()
const router = useRouter()
const sessionId = route.params.sessionId as string

const messages = ref<Message[]>([])
const inputText = ref('')
const loading = ref(false)
const streamingReply = ref(false)
const currentStage = ref('intake')
const totalTurns = ref(0)
const isFinished = ref(false)
const report = ref<GuidanceReport | null>(null)
const missingDocuments = ref<string[]>([])
const messagesEl = ref<HTMLElement>()

function docStatusType(status: string) {
  if (status === 'provided') return 'success'
  if (status === 'optional') return 'info'
  return 'warning'
}

function docStatusLabel(status: string) {
  if (status === 'provided') return '已提供'
  if (status === 'optional') return '可选'
  return '待补充'
}

async function sendMessage() {
  const text = inputText.value.trim()
  if (!text || loading.value) return

  messages.value.push({ role: 'user', content: text })
  inputText.value = ''
  loading.value = true
  await scrollToBottom()

  // 不预插入气泡：等第一个 token 或 done 事件到来时再插入，
  // 避免与"思考中..."条件气泡同时出现导致双气泡。
  let streamBubbleIndex = -1

  return new Promise<void>((resolve) => {
    guidanceApi.chatStream(sessionId, text, {
      onToken: async (chunk) => {
        if (streamBubbleIndex === -1) {
          messages.value.push({ role: 'assistant', content: '' })
          streamBubbleIndex = messages.value.length - 1
          streamingReply.value = true
        }
        messages.value[streamBubbleIndex].content += chunk
        await scrollToBottom()
      },
      onDone: async (meta) => {
        streamingReply.value = false
        currentStage.value = meta.current_stage
        totalTurns.value = meta.total_turns
        missingDocuments.value = meta.missing_documents ?? []

        if (streamBubbleIndex === -1) {
          if (meta.reply) {
            messages.value.push({ role: 'assistant', content: meta.reply })
            streamBubbleIndex = messages.value.length - 1
          }
        } else if (!messages.value[streamBubbleIndex]?.content && meta.reply) {
          messages.value[streamBubbleIndex].content = meta.reply
        }

        if (meta.is_finished) {
          isFinished.value = true
          await fetchReport()
        }

        loading.value = false
        await scrollToBottom()
        resolve()
      },
      onError: async (_err) => {
        streamingReply.value = false
        if (streamBubbleIndex !== -1 && !messages.value[streamBubbleIndex]?.content) {
          messages.value.splice(streamBubbleIndex, 1)
        }
        ElMessage.error('发送失败，请重试')
        loading.value = false
        await scrollToBottom()
        resolve()
      },
    })
  })
}

async function endGuidance() {
  inputText.value = '结束引导'
  await sendMessage()
}

async function fetchReport() {
  try {
    const { data } = await guidanceApi.getReport(sessionId)
    report.value = data
  } catch { /* 尚未生成完成 */ }
}

async function scrollToBottom() {
  await nextTick()
  if (messagesEl.value) {
    messagesEl.value.scrollTop = messagesEl.value.scrollHeight
  }
}

onMounted(async () => {
  const openingMessage = (history.state as any)?.openingMessage
  if (openingMessage) {
    messages.value.push({ role: 'assistant', content: openingMessage })
  }

  try {
    const { data } = await guidanceApi.getReport(sessionId)
    if (data?.overall_score !== undefined) {
      isFinished.value = true
      report.value = data
      currentStage.value = 'finished'
      missingDocuments.value = data.missing_documents ?? []
    }
  } catch { /* 尚未结束 */ }
})
</script>

<style scoped>
.guidance-chat { max-width: 900px; }
.chat-card { display: flex; flex-direction: column; }
.chat-messages {
  height: calc(100vh - 56px - 48px - 120px - 200px);
  overflow-y: auto;
  padding: 8px 0;
}
.chat-input-area { border-top: 1px solid #f0f0f0; padding-top: 12px; margin-top: 12px; }
.input-actions {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-top: 8px;
}
.missing-hint { font-size: 12px; color: #d46b08; }
.overall-score { font-size: 52px; font-weight: 700; color: #1677ff; line-height: 1; }
.report-comment { font-size: 14px; color: #595959; line-height: 1.8; }
.claim-summary {
  font-size: 13px;
  color: #595959;
  line-height: 1.7;
  background: #fafafa;
  border-radius: 4px;
  padding: 8px 10px;
  margin-top: 8px;
}
.report-section-title { font-weight: 500; margin-bottom: 8px; }
.report-list { padding-left: 20px; margin: 0; font-size: 14px; line-height: 1.8; }
.report-card { margin-bottom: 16px; }
.timeline-title { font-weight: 500; font-size: 14px; }
.timeline-desc { font-size: 13px; color: #595959; line-height: 1.6; }
</style>
