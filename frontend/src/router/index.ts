import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
      meta: { public: true },
    },
    {
      path: '/',
      component: () => import('@/components/layout/AppLayout.vue'),
      meta: { requiresAuth: true },
      children: [
        {
          path: '',
          redirect: '/dashboard',
        },
        {
          path: 'dashboard',
          name: 'dashboard',
          component: () => import('@/views/DashboardView.vue'),
        },
        {
          path: 'chat',
          name: 'chat',
          component: () => import('@/views/UnifiedChatView.vue'),
        },
        {
          path: 'qa',
          name: 'qa',
          component: () => import('@/views/qa/QAChatView.vue'),
        },
        {
          path: 'claims',
          name: 'claims',
          component: () => import('@/views/claims/ClaimSubmitView.vue'),
        },
        {
          path: 'claims/:reviewId',
          name: 'claim-review',
          component: () => import('@/views/claims/ClaimReviewReportView.vue'),
        },
        {
          path: 'pipelines/:pipelineId',
          name: 'pipeline-run',
          component: () => import('@/views/pipelines/PipelineRunView.vue'),
        },
        {
          path: 'adjudications',
          name: 'adjudications',
          component: () => import('@/views/adjudications/AdjudicationQueueView.vue'),
        },
        {
          path: 'adjudications/:adjudicationId',
          name: 'adjudication-detail',
          component: () => import('@/views/adjudications/AdjudicationDetailView.vue'),
        },
        {
          path: 'guidance',
          name: 'guidance',
          component: () => import('@/views/guidance/GuidanceSetupView.vue'),
        },
        {
          path: 'guidance/:sessionId',
          name: 'guidance-chat',
          component: () => import('@/views/guidance/GuidanceChatView.vue'),
        },
        // 知识库运营（核赔员/主管/管理员）
        {
          path: 'knowledge/pending',
          name: 'knowledge-pending',
          component: () => import('@/views/knowledge/KnowledgePendingView.vue'),
          meta: { requiresStaff: true },
        },
      ],
    },
    {
      path: '/:pathMatch(.*)*',
      redirect: '/dashboard',
    },
  ],
})

router.beforeEach((to, _from, next) => {
  const auth = useAuthStore()

  if (to.meta.public) {
    if (auth.isLoggedIn && to.name === 'login') return next('/dashboard')
    return next()
  }

  if (!auth.isLoggedIn) return next('/login')

  if (to.meta.requiresStaff && !auth.isStaff) return next('/dashboard')

  next()
})

export default router
