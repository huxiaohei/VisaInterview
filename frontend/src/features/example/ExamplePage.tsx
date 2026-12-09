import { UploadOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Card, Space, Spin, Typography, Upload } from 'antd'
import { useEffect, useState } from 'react'
import { api, errorMessage } from '../../api/client'
import type { components } from '../../api/schema'
import { NOTIFICATIONS_QUERY_KEY } from '../../app/layout/NotificationBell'

// 接口类型一律取自 make api-types 生成的 schema，不手写。
type FileOut = components['schemas']['FileOut']
type RunCreated = components['schemas']['RunCreated']
type RunOut = components['schemas']['RunOut']

const POLL_MS = 2000

export default function ExamplePage() {
  const queryClient = useQueryClient()
  const [runId, setRunId] = useState<string | null>(null)

  // 两步：先上传文件拿到 file_id，再用它建任务。
  const start = useMutation({
    mutationFn: async (file: File) => {
      const form = new FormData()
      form.append('file', file)
      const uploaded = await api<FileOut>('/api/files', { method: 'POST', body: form })
      return api<RunCreated>('/api/example/runs', {
        method: 'POST',
        json: { file_id: uploaded.id },
      })
    },
    onMutate: () => setRunId(null),
    onSuccess: (run) => setRunId(run.id),
  })

  // 后台任务的结果靠轮询取：没结束时每 2 秒查一次，结束后停。
  const run = useQuery({
    queryKey: ['example', 'run', runId],
    queryFn: () => api<RunOut>(`/api/example/runs/${runId}`),
    enabled: runId !== null,
    refetchInterval: (query) => (query.state.data?.status === 'pending' ? POLL_MS : false),
  })

  const status = run.data?.status
  useEffect(() => {
    // 任务完成时后端发了一条通知，让铃铛马上刷新，不用等它自己的定时刷新。
    if (status === 'done') void queryClient.invalidateQueries({ queryKey: NOTIFICATIONS_QUERY_KEY })
  }, [status, queryClient])

  const error = start.error ?? run.error
  const working = start.isPending || (runId !== null && (run.isLoading || status === 'pending'))

  return (
    <Card title="示范：上传文件并生成摘要">
      <Space direction="vertical" size="middle" style={{ width: '100%' }}>
        <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
          这个页面演示完整链路：上传文件 → 后台任务 → 调用模型 → 保存结果 → 页面显示。支持 PDF、JPG、PNG。
        </Typography.Paragraph>
        <Upload
          accept=".pdf,.jpg,.jpeg,.png"
          maxCount={1}
          showUploadList={false}
          disabled={working}
          beforeUpload={(file) => {
            start.mutate(file)
            return false // 不用 antd 自带的上传，统一走 api()
          }}
        >
          <Button icon={<UploadOutlined />} type="primary" loading={start.isPending}>
            选择文件
          </Button>
        </Upload>

        {error && <Alert type="error" showIcon message={errorMessage(error)} />}
        {!error && working && (
          <Space>
            <Spin size="small" />
            <span>正在生成摘要，通常需要几秒到几十秒……</span>
          </Space>
        )}
        {status === 'done' && (
          <Alert type="success" showIcon message="摘要" description={run.data?.summary} />
        )}
        {status === 'failed' && (
          <Alert type="error" showIcon message="摘要生成失败，请重新上传再试一次" />
        )}
      </Space>
    </Card>
  )
}

/** 页面级的角色限制写在页面自己这里；真正的权限检查在后端。 */
