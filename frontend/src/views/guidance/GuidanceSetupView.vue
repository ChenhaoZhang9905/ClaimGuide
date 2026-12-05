<template>
  <div class="guidance-setup">
    <el-card style="max-width: 620px">
      <template #header><span>🧭 开始理赔引导</span></template>

      <el-form :model="form" label-width="120px">
        <el-form-item label="险种">
          <el-select v-model="form.claimType" style="width: 100%">
            <el-option
              v-for="opt in claimTypes"
              :key="opt.value"
              :label="opt.label"
              :value="opt.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="保单号（可选）">
          <el-input v-model="form.policyNo" placeholder="例如 POL-AUTO-2026-001" />
        </el-form-item>
        <el-form-item label="关联案件（可选）">
          <el-select
            v-model="form.reviewId"
            placeholder="选择已初审的案件（可选）"
            clearable
            style="width: 100%"
          >
            <el-option
              v-for="r in reviewHistory"
              :key="r.review_id"
              :label="`${r.case_no || r.review_id.slice(0, 8)} · ${claimTypeLabel(r.claim_type)}`"
              :value="r.review_id"
            />
          </el-select>
          <div class="form-tip">关联案件后，引导会复用案件画像，减少重复询问。</div>
        </el-form-item>
        <el-form-item>
          <el-button
            type="primary"
            :loading="loading"
            @click="startGuidance"
          >
            开始引导
          </el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <el-card style="margin-top: 16px; max-width: 900px">
      <template #header>
        <span>历史引导记录</span>
        <el-button style="float: right" :icon="Refresh" circle size="small" @click="fetchHistory" />
      </template>
      <el-empty v-if="!history.length" description="暂无记录" />
      <el-table v-else :data="history" size="small">
        <el-table-column prop="claim_type_label" label="险种" width="100" />
        <el-table-column label="材料准备度" width="120">
          <template #default="{ row }">
            <span v-if="row.overall_score !== null && row.overall_score !== undefined">
              {{ row.overall_score }} / 100
            </span>
            <el-tag v-else type="info" size="small">进行中</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.status === 'finished' ? 'success' : 'warning'" size="small">
              {{ row.status === 'finished' ? '已完成' : '进行中' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="时间" width="180" />
        <el-table-column label="操作" width="100">
          <template #default="{ row }">
            <el-button
              text type="primary" size="small"
              @click="router.push(`/guidance/${row.session_id}`)"
            >
              {{ row.status === 'finished' ? '查看报告' : '继续' }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import { guidanceApi, type SessionListItem } from '@/api/guidance'
import { claimsApi, type ReviewListItem } from '@/api/claims'
import { claimTypeLabel } from '@/constants/claims'

const router = useRouter()
const loading = ref(false)
const form = reactive({ claimType: 'auto', policyNo: '', reviewId: '' })
const history = ref<SessionListItem[]>([])
const reviewHistory = ref<ReviewListItem[]>([])

const claimTypes = [
  { value: 'auto', label: '车险' },
  { value: 'accident', label: '意外险' },
  { value: 'property', label: '家财险' },
  { value: 'general', label: '综合咨询' },
]

async function startGuidance() {
  loading.value = true
  try {
    const { data } = await guidanceApi.startSession({
      claim_type: form.claimType,
      policy_no: form.policyNo || null,
      claim_review_id: form.reviewId || null,
    })
    router.push({
      path: `/guidance/${data.session_id}`,
      state: {
        openingMessage: data.message,
        claimTypeLabel: data.claim_type_label,
      },
    })
  } finally {
    loading.value = false
  }
}

async function fetchHistory() {
  try {
    const { data } = await guidanceApi.listSessions()
    history.value = data.items
  } catch { /* ignore */ }
}

onMounted(async () => {
  fetchHistory()
  try {
    const { data } = await claimsApi.listReviews()
    reviewHistory.value = data.items.filter(r => r.status === 'done')
  } catch { /* ignore */ }
})
</script>

<style scoped>
.guidance-setup { max-width: 900px; }
.form-tip { font-size: 12px; color: #8c8c8c; margin-top: 4px; }
</style>
