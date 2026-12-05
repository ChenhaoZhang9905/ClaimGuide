<template>
  <div class="adjudication-queue">
    <el-card v-if="auth.isStaff">
      <template #header>
        <span>⚖️ 待人工确认核赔单</span>
        <el-button style="float: right" :icon="Refresh" circle size="small" @click="fetchPending" />
      </template>

      <el-empty v-if="!pending.length" description="暂无待确认核赔单" />
      <el-table v-else :data="pending" v-loading="loading" size="default">
        <el-table-column prop="case_no" label="案件号" width="200" />
        <el-table-column label="险种" width="90">
          <template #default="{ row }">{{ claimTypeLabel(row.claim_type) }}</template>
        </el-table-column>
        <el-table-column label="索赔金额" width="120">
          <template #default="{ row }">{{ row.claim_amount ?? '—' }} 元</template>
        </el-table-column>
        <el-table-column label="AI 建议金额" width="130">
          <template #default="{ row }">
            <b style="color: #1d4ed8">{{ row.ai_amount ?? '—' }}</b> 元
          </template>
        </el-table-column>
        <el-table-column label="风险标记" width="100">
          <template #default="{ row }">
            <el-tag :type="row.risk_count > 0 ? 'warning' : 'success'" size="small">
              {{ row.risk_count }} 项
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="生成时间" width="180" />
        <el-table-column label="操作" width="100">
          <template #default="{ row }">
            <el-button type="primary" text size="small" @click="open(row.adjudication_id)">
              审阅确认
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card :style="{ marginTop: auth.isStaff ? '16px' : '0' }">
      <template #header>
        <span>{{ auth.isStaff ? '全部核赔记录' : '我的理赔结论' }}</span>
        <el-button style="float: right" :icon="Refresh" circle size="small" @click="fetchHistory" />
      </template>

      <el-empty v-if="!history.length" :description="auth.isStaff ? '暂无核赔记录' : '暂无已发布的理赔结论'" />
      <el-table v-else :data="history" size="small" v-loading="historyLoading">
        <el-table-column prop="case_no" label="案件号" width="200" />
        <el-table-column label="险种" width="90">
          <template #default="{ row }">{{ claimTypeLabel(row.claim_type) }}</template>
        </el-table-column>
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag :type="statusType(row.status)" size="small">
              {{ STATUS_LABELS[row.status] ?? row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="核赔结论" width="110">
          <template #default="{ row }">
            <el-tag v-if="row.decision" :type="DECISION_TAG_TYPES[row.decision] ?? 'info'" size="small">
              {{ DECISION_LABELS[row.decision] ?? row.decision }}
            </el-tag>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column label="AI 金额" width="110">
          <template #default="{ row }">{{ row.ai_amount ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="核定金额" width="110">
          <template #default="{ row }">
            <span v-if="row.approved_amount !== undefined && row.approved_amount !== null">
              <b style="color: #1d4ed8">{{ row.approved_amount }}</b>
            </span>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="生成时间" width="180" />
        <el-table-column label="操作" width="90">
          <template #default="{ row }">
            <el-button text type="primary" size="small" @click="open(row.adjudication_id)">
              查看
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import { adjudicationsApi, type PendingAdjudicationItem, type AdjudicationListItem } from '@/api/adjudications'
import { useAuthStore } from '@/stores/auth'
import {
  DECISION_LABELS,
  DECISION_TAG_TYPES,
  STATUS_LABELS,
  claimTypeLabel,
} from '@/constants/claims'

const router = useRouter()
const auth = useAuthStore()

const pending = ref<PendingAdjudicationItem[]>([])
const history = ref<AdjudicationListItem[]>([])
const loading = ref(false)
const historyLoading = ref(false)

function statusType(status: string) {
  if (status === 'published') return 'success'
  if (status === 'pending_review') return 'warning'
  if (status === 'failed') return 'danger'
  return 'info'
}

function open(id: string) {
  router.push(`/adjudications/${id}`)
}

async function fetchPending() {
  if (!auth.isStaff) return
  loading.value = true
  try {
    const { data } = await adjudicationsApi.listPending()
    pending.value = data.items
  } finally {
    loading.value = false
  }
}

async function fetchHistory() {
  historyLoading.value = true
  try {
    const { data } = await adjudicationsApi.list()
    history.value = data.items
  } finally {
    historyLoading.value = false
  }
}

onMounted(() => {
  fetchPending()
  fetchHistory()
})
</script>

<style scoped>
.adjudication-queue { max-width: 1100px; }
</style>
