import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import AppShell from '../views/AppShell.vue'
import UserQuizHistory from '../pages/UserQuizHistory.vue'

// 导出 routes：测试里用 memory history 复用同一份路由表，
// 免得测试自己再抄一遍路径（抄了就会和真实路由漂移）。
export const routes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'AppShell',
    component: AppShell,
    meta: { requiresAuth: true },
  },
  {
    path: '/user/quiz-history',
    name: 'UserQuizHistory',
    component: UserQuizHistory,
    meta: { requiresAuth: true },
  },
]

export const router = createRouter({
  history: createWebHistory(),
  routes,
})
