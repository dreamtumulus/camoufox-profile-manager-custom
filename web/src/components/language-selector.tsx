'use client'

import { useI18n } from '@/components/i18n-provider'
import { SelectField } from '@/components/select-field'
import type { Locale } from '@/lib/i18n'

const languages = [
  { value: 'en', label: 'English', lang: 'en' },
  { value: 'ru', label: 'Русский', lang: 'ru' },
  { value: 'zh-CN', label: '简体中文', lang: 'zh-CN' },
] satisfies { value: Locale; label: string; lang: string }[]

export function LanguageSelector() {
  const { locale, setLocale, t } = useI18n()
  return <SelectField label={t('Language')} value={locale} options={languages} onChange={setLocale} />
}
