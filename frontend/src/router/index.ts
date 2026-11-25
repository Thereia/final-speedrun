import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import AppShell from '../views/AppShell.vue'
import QuizSetDetail from '../pages/QuizSetDetail.vue'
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
  {
    // 试题集页：产物区点开一套就到这里（§5.2）。
    // props: true 把 `:id` 直接交给页面，页面不必自己碰 route 对象，单测里传 prop 就够。
    path: '/quiz-sets/:id',
    name: 'QuizSetDetail',
    component: QuizSetDetail,
    props: true,
    meta: { requiresAuth: true },
  },
]

export const router = createRouter({
  history: createWebHistory(),
  routes,
})
