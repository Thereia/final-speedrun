import http from './index'

/** 一个配置项的展示口径：值永远不回明文，只有「配了没有」和末四位。 */
export interface ModelSettingField {
  label: string
  configured: boolean
  source: 'app_settings' | 'env' | null
  hint: string
}

export interface ModelSettingsView {
  fields: Record<string, ModelSettingField>
  /** 大模型这条链配好了没有（问答 / 出题 / 判卷都靠它） */
  chat_ready: boolean
  /** 向量化这条链配好了没有（没有它，课件传上去也搜不到） */
  embedding_ready: boolean
  /** 两条都齐才算开箱可用，前端据此决定要不要提示 */
  ready: boolean
}

/** 部分更新；传空串表示「清掉这一项，回落到 .env」。 */
export interface ModelSettingsPatch {
  chat_base_url?: string
  chat_api_key?: string
  chat_model?: string
  chat_vision_model?: string
  zhipu_api_key?: string
}

export async function getModelSettings(): Promise<ModelSettingsView> {
  const { data } = await http.get<ModelSettingsView>('/settings/models')
  return data
}

export async function saveModelSettings(
  patch: ModelSettingsPatch,
): Promise<ModelSettingsView> {
  const { data } = await http.put<ModelSettingsView>('/settings/models', patch)
  return data
}
