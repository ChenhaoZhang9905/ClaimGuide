<template>
  <div class="knowledge-pending">
    <el-card>
      <template #header>
        <div class="card-header">
          <span>📚 条款知识库待补充</span>
          <el-button :icon="Refresh" circle size="small" @click="load" />
        </div>
      </template>

      <el-alert
        type="info"
        :closable="false"
        title="条款问答置信度偏低的问题会自动进入待补充队列，由核赔员或知识库运营人员补录条款后重新入库。"
        style="margin-bottom: 16px"
      />

      <el-radio-group v-model="status" size="small" style="margin-bottom: 12px" @change="load">
        <el-radio-button value="pending">待处理</el-radio-button>
        <el-radio-button value="resolved">已补充</el-radio-button>
        <el-radio-button value="dismissed">已忽略</el-radio-button>
      </el-radio-group>

      <el-table v-loading="loading" :data="items" size="default">
        <el-table-column prop="question" label="问题" min-width="320" show-overflow-tooltip />
        <el-table-column label="关联产品" width="180">
          <template #default="{ row }">{{ row.product_name ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="置信度" width="100">
          <template #default="{ row }">
            <el-tag :type="row.confidence < 0.5 ? 'danger' : 'warning'" size="small">
              {{ (row.confidence * 100).toFixed(1) }}%
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="进入时间" width="180" />
        <el-table-column label="补充解读" min-width="240" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.answer">{{ row.answer }}</span>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="160" fixed="right">
          <template #default="{ row }">
            <template v-if="row.status === 'pending'">
              <el-button link type="primary" size="small" @click="handleResolve(row, 'resolved')">
                补录解读
              </el-button>
              <el-button link type="info" size="small" @click="handleResolve(row, 'dismissed')">
                忽略
              </el-button>
            </template>
            <span v-else class="muted">已处理</span>
          </template>
        </el-table-column>
      </el-table>

      <el-empty v-if="!loading && !items.length" description="当前没有待处理的条款问题" />
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import { knowledgeApi, type PendingKnowledgeItem } from '@/api/knowledge'

const items = ref<PendingKnowledgeItem[]>([])
const loading = ref(false)
const status = ref('pending')

async function load() {
  loading.value = true
  try {
    const data = await knowledgeApi.listPending(status.value)
    items.value = data.items
  } finally {
    loading.value = false
  }
}

async function handleResolve(row: PendingKnowledgeItem, action: 'resolved' | 'dismissed') {
  if (action === 'dismissed') {
    try {
      await ElMessageBox.confirm('忽略后该问题不会写入知识库，确定忽略？', '提示', {
        type: 'warning',
        confirmButtonText: '忽略',
        cancelButtonText: '取消',
      })
    } catch {
      return
    }
    loading.value = true
    try {
      await knowledgeApi.resolve(row.id, 'dismissed')
      ElMessage.success('已忽略')
      await load()
    } finally {
      loading.value = false
    }
    return
  }

  let answer = ''
  try {
    const { value } = await ElMessageBox.prompt(
      `问题：${row.question}`,
      '补录核赔解读',
      {
        confirmButtonText: '写入知识库',
        cancelButtonText: '取消',
        inputType: 'textarea',
        inputPlaceholder: '请写出条款依据与结论，至少 10 个字…',
        inputValidator: (v: string) => (v && v.trim().length >= 10) || '至少输入 10 个字',
      },
    )
    answer = (value || '').trim()
  } catch {
    return
  }

  loading.value = true
  try {
    await knowledgeApi.resolve(row.id, 'resolved', answer)
    ElMessage.success('解读已写入知识库，同类问题可直接检索')
    await load()
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.knowledge-pending { max-width: 1100px; }
.card-header { display: flex; align-items: center; justify-content: space-between; }
.muted { color: #9ca3af; font-size: 12px; }
</style>
