import { useMutation } from '@tanstack/react-query'
import { Alert, Button, Checkbox, Collapse, Drawer, Input, Space, Tag, Typography } from 'antd'
import { useState } from 'react'
import { api, errorMessage } from '../../api/client'
import { fileUrl } from './shared'
import type { MaterialField, MaterialOut } from './shared'

type Edit = { key: string; value: string; confirmed: boolean }

const toEdits = (m: MaterialOut | null): Edit[] =>
  (m?.fields ?? []).map((f) => ({ key: f.key, value: f.value, confirmed: f.confirmed }))

const LOW_STYLE = { background: '#fffbe6', border: '1px solid #ffe58f' }

function FieldRow(props: {
  field: MaterialField
  edit: Edit
  readOnly: boolean
  onChange: (patch: Partial<Edit>) => void
}) {
  const { field, edit, readOnly } = props
  const id = `material-field-${field.key}`
  const low = field.confidence === 'low'
  const changed = field.model_value !== '' && edit.value !== field.model_value
  return (
    <div style={{ padding: 8, borderRadius: 6, ...(low ? LOW_STYLE : {}) }}>
      <Space size={8} wrap>
        <label htmlFor={id} style={{ fontWeight: 500 }}>
          {field.label}
        </label>
        {low && <Tag color="gold">把握不大，请重点核对</Tag>}
        {field.confidence === 'none' && <Tag>没有识别到，文件里有的话请补填</Tag>}
      </Space>
      <div style={{ display: 'flex', gap: 12, alignItems: 'center', marginTop: 4 }}>
        <Input
          id={id}
          value={edit.value}
          readOnly={readOnly}
          onChange={(e) => props.onChange({ value: e.target.value })}
        />
        <Checkbox
          checked={edit.confirmed}
          disabled={readOnly}
          onChange={(e) => props.onChange({ confirmed: e.target.checked })}
          style={{ whiteSpace: 'nowrap' }}
        >
          已确认
        </Checkbox>
      </div>
      {field.evidence && (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          原文：{field.evidence}
        </Typography.Text>
      )}
      {changed && (
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            系统识别的是：{field.model_value}
          </Typography.Text>
        </div>
      )}
    </div>
  )
}

/** 核对一份材料的抽取结果：逐项修正、确认。历史版本只能看。 */
export default function MaterialDrawer(props: {
  material: MaterialOut | null
  onClose: () => void
  onSaved?: () => void
}) {
  const m = props.material
  const [edits, setEdits] = useState<Edit[]>([])

  // 换了一份材料，或者这份材料被重新识别了，才用服务器的值重置表单；否则保留正在改的内容
  const resetKey = m ? `${m.id}:${m.status}:${m.type}` : ''
  const [seenKey, setSeenKey] = useState('')
  if (resetKey !== seenKey) {
    setSeenKey(resetKey)
    setEdits(toEdits(m))
  }

  const save = useMutation({
    mutationFn: (confirmAll: boolean) =>
      confirmAll
        ? api<MaterialOut>(`/api/materials/${m!.id}/confirm`, { method: 'POST', json: { fields: edits } })
        : api<MaterialOut>(`/api/materials/${m!.id}/fields`, { method: 'PUT', json: { fields: edits } }),
    onSuccess: (saved) => {
      setEdits(toEdits(saved))
      props.onSaved?.()
    },
  })

  const readOnly = !m?.is_current || m.status === 'processing'
  const ready = m !== null && edits.length === m.fields.length

  return (
    <Drawer
      title={m ? `${m.type_label}：${m.file.filename}（第 ${m.version} 版）` : ''}
      width={640}
      open={m !== null}
      onClose={() => {
        save.reset()
        props.onClose()
      }}
      footer={
        m &&
        !readOnly && (
          <Space>
            <Button type="primary" loading={save.isPending} onClick={() => save.mutate(true)}>
              全部确认
            </Button>
            <Button loading={save.isPending} onClick={() => save.mutate(false)}>
              只保存修改
            </Button>
            {m.confirmed_at && <Tag color="success">这份材料已确认</Tag>}
          </Space>
        )
      }
    >
      {m && (
        <Space direction="vertical" style={{ width: '100%' }}>
          <Space split="·" wrap>
            <a href={fileUrl(m.file.id)} target="_blank" rel="noreferrer">
              打开原文件对照
            </a>
            {m.summary && <span>{m.summary}</span>}
          </Space>
          {!m.is_current && <Alert type="info" showIcon message="这是历史版本，只能查看。" />}
          {m.status === 'failed' && m.error && <Alert type="error" showIcon message={m.error} />}
          {save.error && <Alert type="error" showIcon message={errorMessage(save.error)} />}
          {!readOnly && m.fields.length > 0 && (
            <Typography.Text type="secondary">
              对照原文件逐项核对。有错就直接改，改完勾"已确认"；也可以核对完后点下面的"全部确认"。
              带黄色底的是系统把握不大的，请重点看。
            </Typography.Text>
          )}
          {m.fields.length === 0 && m.status !== 'processing' && (
            <Alert type="info" showIcon message="这类材料没有需要核对的字段，直接点「全部确认」即可。" />
          )}
          {ready &&
            m.fields.map((f, i) => (
              <FieldRow
                key={f.key}
                field={f}
                edit={edits[i]}
                readOnly={readOnly}
                onChange={(patch) =>
                  setEdits((old) => old.map((e, j) => (j === i ? { ...e, ...patch } : e)))
                }
              />
            ))}
          {m.text && (
            <Collapse
              size="small"
              items={[
                {
                  key: 'text',
                  label: '文件全文（系统读到的文字）',
                  children: (
                    <pre style={{ whiteSpace: 'pre-wrap', margin: 0, fontSize: 12 }}>{m.text}</pre>
                  ),
                },
              ]}
            />
          )}
        </Space>
      )}
    </Drawer>
  )
}
