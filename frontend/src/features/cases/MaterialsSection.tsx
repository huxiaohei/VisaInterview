import { UploadOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Card, Popconfirm, Select, Space, Table, Tag, Typography, Upload } from 'antd'
import { useEffect, useState } from 'react'
import { api, errorMessage } from '../../api/client'
import { NOTIFICATIONS_QUERY_KEY } from '../../app/layout/NotificationBell'
import MaterialDrawer from './MaterialDrawer'
import VersionsModal from './VersionsModal'
import { UPLOAD_ACCEPT, fileUrl, keys } from './shared'
import type { FileOut, MaterialOut, MaterialPage, MaterialTypeOut } from './shared'

const POLL_MS = 2000

function StatusTag({ m }: { m: MaterialOut }) {
  if (m.status === 'processing') return <Tag color="processing">识别中……</Tag>
  if (m.status === 'failed') return <Tag color="error">识别失败</Tag>
  if (m.confirmed_at) return <Tag color="success">已确认</Tag>
  return (
    <Space size={4} wrap>
      <Tag color="warning">待确认（{m.unconfirmed_field_count} 项）</Tag>
      {m.low_confidence_count > 0 && <Tag color="gold">{m.low_confidence_count} 项需重点核对</Tag>}
    </Space>
  )
}

/** 个案页的材料部分：上传、列表、改类型、核对、替换、历史版本、删除。 */
export default function MaterialsSection({ caseId }: { caseId: string }) {
  const queryClient = useQueryClient()
  const [openId, setOpenId] = useState<string | null>(null)
  const [versionsOf, setVersionsOf] = useState<string | null>(null)

  const types = useQuery({
    queryKey: keys.types,
    queryFn: () => api<MaterialTypeOut[]>('/api/materials/types'),
    staleTime: Infinity,
  })
  const list = useQuery({
    queryKey: keys.materials(caseId),
    queryFn: () => api<MaterialPage>(`/api/materials?case_id=${caseId}`),
    // 有材料在识别时每 2 秒查一次，都识别完就停
    refetchInterval: (q) =>
      q.state.data?.items.some((m) => m.status === 'processing') ? POLL_MS : false,
  })
  const items = list.data?.items ?? []

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: keys.materials(caseId) })
    void queryClient.invalidateQueries({ queryKey: keys.case(caseId) })
    void queryClient.invalidateQueries({ queryKey: keys.facts(caseId) })
  }

  // 识别结束后，个案的"下一步"和通知铃铛（识别失败会发通知）跟着刷新
  const signature = items.map((m) => `${m.id}:${m.status}`).join(',')
  useEffect(() => {
    if (!signature) return
    void queryClient.invalidateQueries({ queryKey: keys.case(caseId) })
    void queryClient.invalidateQueries({ queryKey: keys.facts(caseId) })
    void queryClient.invalidateQueries({ queryKey: NOTIFICATIONS_QUERY_KEY })
  }, [signature, caseId, queryClient])

  // 两步：先上传文件拿到 file_id，再用它建材料（replacesId 不为空就是替换）
  const upload = useMutation({
    mutationFn: async (v: { file: File; replacesId?: string }) => {
      const form = new FormData()
      form.append('file', v.file)
      form.append('case_id', caseId)
      const uploaded = await api<FileOut>('/api/files', { method: 'POST', body: form })
      const json = { case_id: caseId, file_id: uploaded.id, replaces_id: v.replacesId }
      return api<MaterialOut>('/api/materials', { method: 'POST', json })
    },
    onSettled: refresh,
  })
  const changeType = useMutation({
    mutationFn: (v: { id: string; type: string }) =>
      api<MaterialOut>(`/api/materials/${v.id}`, { method: 'PATCH', json: { type: v.type } }),
    onSettled: refresh,
  })
  const retry = useMutation({
    mutationFn: (id: string) => api<MaterialOut>(`/api/materials/${id}/retry`, { method: 'POST' }),
    onSettled: refresh,
  })
  const remove = useMutation({
    mutationFn: (id: string) => api(`/api/materials/${id}`, { method: 'DELETE' }),
    onSettled: refresh,
  })

  const error = list.error ?? upload.error ?? changeType.error ?? retry.error ?? remove.error
  const missing = (list.data?.checklist ?? []).filter((c) => !c.satisfied).map((c) => c.label)
  const typeOptions = (types.data ?? []).map((t) => ({
    value: t.key,
    label: `${t.label}（${t.category}）`,
  }))

  return (
    <Card
      title="材料"
      extra={
        <Upload
          accept={UPLOAD_ACCEPT}
          multiple
          showUploadList={false}
          beforeUpload={(file) => {
            upload.mutate({ file })
            return false // 不用 antd 自带的上传，统一走 api()
          }}
        >
          <Button type="primary" icon={<UploadOutlined />} loading={upload.isPending}>
            上传材料
          </Button>
        </Upload>
      }
    >
      <Space direction="vertical" style={{ width: '100%' }}>
        <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
          支持 PDF、图片（JPG、PNG、手机照片 HEIC 等）、Word、Excel（新旧版都可以）、文本文件，单个文件不超过 20MB，可一次选多个。上传后系统自动识别材料类型并抽取信息，
          请逐份点"核对"确认或修正。
        </Typography.Paragraph>
        {error && <Alert type="error" showIcon message={errorMessage(error)} />}
        {list.data && missing.length > 0 && (
          <Alert type="warning" showIcon message={`还缺：${missing.join('；')}`} />
        )}
        <Table<MaterialOut>
          rowKey="id"
          size="middle"
          loading={list.isLoading}
          dataSource={items}
          pagination={false}
          locale={{ emptyText: '还没有上传材料' }}
          columns={[
            {
              title: '文件',
              render: (_, m) => (
                <Space direction="vertical" size={0}>
                  <a href={fileUrl(m.file.id)} target="_blank" rel="noreferrer">
                    {m.file.filename}
                  </a>
                  {m.summary && <Typography.Text type="secondary">{m.summary}</Typography.Text>}
                  {m.status === 'failed' && m.error && (
                    <Typography.Text type="danger">{m.error}</Typography.Text>
                  )}
                </Space>
              ),
            },
            {
              title: '材料类型（可改）',
              width: 260,
              render: (_, m) => (
                <Space direction="vertical" size={0}>
                  <Select
                    aria-label={`${m.file.filename} 的材料类型`}
                    style={{ width: 240 }}
                    value={m.type === 'unclassified' ? undefined : m.type}
                    placeholder="识别中"
                    disabled={m.status === 'processing'}
                    options={typeOptions}
                    showSearch
                    optionFilterProp="label"
                    onChange={(type) => changeType.mutate({ id: m.id, type })}
                  />
                  {m.type_confidence === 'low' && (
                    <Typography.Text type="warning">系统拿不准类型，请确认</Typography.Text>
                  )}
                </Space>
              ),
            },
            {
              title: '版本',
              width: 110,
              render: (_, m) =>
                m.version_count > 1 ? (
                  <Button type="link" size="small" onClick={() => setVersionsOf(m.id)}>
                    第 {m.version} 版（历史）
                  </Button>
                ) : (
                  `第 ${m.version} 版`
                ),
            },
            { title: '状态', render: (_, m) => <StatusTag m={m} /> },
            {
              title: '操作',
              render: (_, m) => (
                <Space size={4} wrap>
                  <Button
                    size="small"
                    type="primary"
                    ghost
                    autoInsertSpace={false}
                    disabled={m.status === 'processing'}
                    onClick={() => setOpenId(m.id)}
                  >
                    核对
                  </Button>
                  {m.status === 'failed' && (
                    <Button size="small" autoInsertSpace={false} onClick={() => retry.mutate(m.id)}>
                      重试
                    </Button>
                  )}
                  <Upload
                    accept={UPLOAD_ACCEPT}
                    showUploadList={false}
                    beforeUpload={(file) => {
                      upload.mutate({ file, replacesId: m.id })
                      return false
                    }}
                  >
                    <Button size="small" autoInsertSpace={false} disabled={m.status === 'processing'}>
                      替换
                    </Button>
                  </Upload>
                  <Popconfirm
                    title="删除这份材料？"
                    description="连同它的历史版本一起删除，不能恢复。"
                    okText="删除"
                    cancelText="取消"
                    onConfirm={() => remove.mutate(m.id)}
                  >
                    <Button size="small" danger autoInsertSpace={false}>
                      删除
                    </Button>
                  </Popconfirm>
                </Space>
              ),
            },
          ]}
        />
      </Space>
      <MaterialDrawer
        material={items.find((m) => m.id === openId) ?? null}
        onClose={() => setOpenId(null)}
        onSaved={refresh}
      />
      <VersionsModal materialId={versionsOf} onClose={() => setVersionsOf(null)} />
    </Card>
  )
}
