'use client'

import { Autocomplete } from '@base-ui/react/autocomplete'
import { Select } from '@base-ui/react/select'
import { Check, ChevronDown } from 'lucide-react'
import { useId, useState } from 'react'

const control = 'group flex h-[38px] w-full items-center overflow-hidden rounded-md border border-[#474b55] bg-[#17181c] text-left text-[14px] font-normal text-ink hover:border-ink-faint data-disabled:opacity-50 data-popup-open:border-signal'
const arrow = 'grid w-[38px] shrink-0 place-items-center self-stretch border-l border-[#393c44] bg-[#24262d] text-[#d5d8df] group-data-popup-open:border-[#514037] group-data-popup-open:bg-[#30231f] group-data-popup-open:text-signal-soft'
const menu = 'max-h-[min(20rem,var(--available-height))] w-[var(--anchor-width)] overflow-y-auto overscroll-contain rounded-md border border-[#41444d] bg-raised p-1 text-[14px] text-ink shadow-lg outline-none'
const item = 'flex min-h-[34px] cursor-pointer select-none items-center justify-between gap-2 rounded-sm px-2.5 py-1 [overflow-wrap:anywhere] outline-none data-selected:bg-[#38271f] data-highlighted:ring-1 data-highlighted:ring-inset data-highlighted:ring-ink-faint'

function Arrow() {
  return <ChevronDown aria-hidden size={18} className="group-data-popup-open:rotate-180" />
}

function Tick() {
  return <Check aria-hidden size={16} className="shrink-0 text-signal-soft" />
}

interface SelectFieldProps<V extends string> {
  id?: string
  label: string
  labelClassName?: string
  hideLabel?: boolean
  className?: string
  value: V | null
  options: { value: V; label: string; lang?: string }[]
  emptyLabel?: string
  hint?: string | null
  disabled?: boolean
  required?: boolean
  onChange: (value: V) => void
  testId?: string
}

export function SelectField<V extends string>({
  id, label, hideLabel, labelClassName = 'mb-1 block text-[12px] text-ink-dim', className, value, options,
  emptyLabel, hint, disabled, required, onChange, testId,
}: SelectFieldProps<V>) {
  const generatedId = useId()
  const fieldId = id ?? generatedId
  return (
    <div className={className}>
      {!hideLabel && (
        <label htmlFor={fieldId} className={labelClassName}>
          {label}{required && <span className="text-danger" aria-hidden> *</span>}
        </label>
      )}
      <Select.Root<V>
        items={options}
        value={value}
        disabled={disabled || !options.length}
        required={required}
        onValueChange={next => { if (next !== null) onChange(next) }}
      >
        <Select.Trigger
          id={fieldId}
          aria-label={hideLabel ? label : undefined}
          aria-describedby={hint ? fieldId + '-hint' : undefined}
          data-testid={testId}
          className={control + ' cursor-pointer justify-between pl-3 disabled:cursor-default'}
        >
          <Select.Value className="truncate pr-2" placeholder={emptyLabel} />
          <span className={arrow}><Arrow /></span>
        </Select.Trigger>
        <Select.Portal>
          <Select.Positioner align="start" alignItemWithTrigger={false} sideOffset={4} className="z-50">
            <Select.Popup className={menu}>
              {options.map(option => (
                <Select.Item key={option.value} value={option.value} lang={option.lang} className={item}>
                  <Select.ItemText>{option.label}</Select.ItemText>
                  <Select.ItemIndicator><Tick /></Select.ItemIndicator>
                </Select.Item>
              ))}
            </Select.Popup>
          </Select.Positioner>
        </Select.Portal>
      </Select.Root>
      {hint && <span id={fieldId + '-hint'} className="mt-1 block text-[11px] text-ink-dim">{hint}</span>}
    </div>
  )
}

interface EditableSelectProps {
  id: string
  value: string
  options: string[]
  toggleLabel: string
  emptyLabel: string
  disabled: boolean
  onChange: (value: string) => void
}

export function EditableSelect({ id, value, options, toggleLabel, emptyLabel, disabled, onChange }: EditableSelectProps) {
  // Start each visit with the full list. Filter only while the user is typing.
  const [filtering, setFiltering] = useState(false)
  return (
    <Autocomplete.Root
      items={options}
      value={value}
      disabled={disabled}
      openOnInputClick
      filter={filtering ? undefined : null}
      onValueChange={(next, event) => {
        setFiltering(event.reason === 'input-change')
        onChange(next)
      }}
      onOpenChange={open => { if (!open) setFiltering(false) }}
    >
      <Autocomplete.InputGroup className={control + ' focus-within:border-signal'}>
        <Autocomplete.Input id={id} autoFocus autoComplete="off" spellCheck={false} className="h-full min-w-0 flex-1 bg-transparent px-3 outline-none" />
        <Autocomplete.Trigger aria-label={toggleLabel} className={arrow + ' cursor-pointer disabled:cursor-default'}><Arrow /></Autocomplete.Trigger>
      </Autocomplete.InputGroup>
      <Autocomplete.Portal>
        <Autocomplete.Positioner align="start" sideOffset={4} className="z-50">
          <Autocomplete.Popup className={menu}>
            <Autocomplete.Empty>
              <div className="px-2.5 py-1.5 text-ink-dim">{emptyLabel}</div>
            </Autocomplete.Empty>
            <Autocomplete.List>
              {(option: string) => (
                <Autocomplete.Item key={option} value={option} className={item} data-selected={option === value ? '' : undefined}>
                  {option}{option === value && <Tick />}
                </Autocomplete.Item>
              )}
            </Autocomplete.List>
          </Autocomplete.Popup>
        </Autocomplete.Positioner>
      </Autocomplete.Portal>
    </Autocomplete.Root>
  )
}
