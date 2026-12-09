import { CheckCircleOutlined, ExclamationCircleOutlined, PlusOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  Button,
  Checkbox,
  Form,
  Input,
  Modal,
  Popconfirm,
  Radio,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from 'antd'
import { useState } from 'react'
import { api, errorMessage } from '../../api/client'
import type { components } from '../../api/schema'
import {
  formatDate,
  isValidSourceUrl,
  options,
  POLICY_CATEGORY_LABELS,
  type PolicyCategory,
} from './labels'

type PolicyEntry = components['schemas']['PolicyEntryOut']
type PolicyEntryIn = components['schemas']['PolicyEntryIn']
type PolicyPage = components['schemas']['Page_PolicyEntryOut_']
type ImportResult = components['schemas']['ImportResult']

const QUERY_KEY = ['knowledge', 'policy-entries']
const COMPANY_QUERY_KEY = ['knowledge', 'company-entries']
const BASE = '/api/knowledge/policy-entries'

export default function PolicyTab() {
  const queryClient = useQueryClient()
  const [categoryFilter, setCategoryFilter] = useState<PolicyCategory | undefined>()
  const [onlyUnverified, setOnlyUnverified] = useState(false)
  const [editing, setEditing] = useState<PolicyEntry | 'new' | null>(null)
  const [form] = Form.useForm<PolicyEntryIn>()

  const list = useQuery({ queryKey: QUERY_KEY, queryFn: () => api<PolicyPage>(BASE) })
  const refresh = () => queryClient.invalidateQueries({ queryKey: QUERY_KEY })

  const save = useMutation({
    mutationFn: (body: PolicyEntryIn) =>
      editing !== null && editing !== 'new'
        ? api<PolicyEntry>(`${BASE}/${editing.id}`, { method: 'PUT', json: body })
        : api<PolicyEntry>(BASE, { method: 'POST', json: body }),
    onSuccess: () => {
      setEditing(null)
      return refresh()
    },
  })
  const verify = useMutation({
    mutationFn: (id: string) => api<PolicyEntry>(`${BASE}/${id}/verify`, { method: 'POST' }),
    onSuccess: refresh,
  })
  const remove = useMutation({
    mutationFn: (id: string) => api(`${BASE}/${id}`, { method: 'DELETE' }),
    onSuccess: refresh,
  })
  const importSeed = useMutation({
    mutationFn: () => api<ImportResult>('/api/knowledge/seed/import', { method: 'POST' }),
    onSuccess: () =>
      Promise.all([refresh(), queryClient.invalidateQueries({ queryKey: COMPANY_QUERY_KEY })]),
  })

  const open = (target: PolicyEntry | 'new') => {
    save.reset()
    form.resetFields()
    if (target !== 'new') {
      form.setFieldsValue({
        category: target.category,
        content: target.content,
        source_url: target.source_url,
      })
    } else if (categoryFilter) {
      form.setFieldsValue({ category: categoryFilter })
    }
    setEditing(target)
  }

  const all = list.data?.items ?? []
  const unverifiedCount = all.filter((e) => e.verified_at === null).length
  const items = all.filter(
    (e) =>
      (!categoryFilter || e.category === categoryFilter) &&
      (!onlyUnverified || e.verified_at === null),
  )
  const actionError = list.error ?? verify.error ?? remove.error ?? importSeed.error
  const editingVerified = editing !== null && editing !== 'new' && editing.verified_at !== null

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
        每条政策必须带官方来源链接。只有已核实的条目才会被预检、模拟面签和评估报告当作依据；
        核实方法是打开来源链接，对照原文确认内容无误后点“标为已核实”。
      </Typography.Paragraph>
      {list.data && (
        <Alert
          type={unverifiedCount > 0 ? 'warning' : 'success'}
          showIcon
          message={`共 ${all.length} 条，其中 ${unverifiedCount} 条未核实`}
        />
      )}
      <Space wrap>
        <Select
          allowClear
          placeholder="全部类别"
          style={{ width: 240 }}
          value={categoryFilter}
          onChange={(v) => setCategoryFilter(v)}
          options={options(POLICY_CATEGORY_LABELS)}
        />
        <Checkbox checked={onlyUnverified} onChange={(e) => setOnlyUnverified(e.target.checked)}>
          只看未核实
        </Checkbox>
        <Button type="primary" icon={<PlusOutlined />} onClick={() => open('new')}>
          新增政策条目
        </Button>
        <Popconfirm
          title="导入初始条目？"
          description="导入系统自带的初始政策条目（全部未核实）和公司资料示例。可以重复执行：已导入过的不会重复，你改过、核实过或删掉的条目不会被动。"
          okText="开始导入"
          cancelText="取消"
          onConfirm={() => importSeed.mutate()}
        >
          <Button loading={importSeed.isPending}>导入初始条目</Button>
        </Popconfirm>
      </Space>
      {importSeed.data && (
        <Alert
          type="info"
          showIcon
          closable
          message={`导入完成：新建 ${importSeed.data.created} 条，更新 ${importSeed.data.updated} 条，跳过 ${importSeed.data.skipped} 条`}
        />
      )}
      {actionError && <Alert type="error" showIcon message={errorMessage(actionError)} />}
      <Table<PolicyEntry>
        rowKey="id"
        loading={list.isLoading}
        dataSource={items}
        pagination={false}
        locale={{ emptyText: '没有政策条目。可以点“导入初始条目”，或手动新增。' }}
        columns={[
          {
            title: '核实状态',
            width: 150,
            render: (_, entry) =>
              entry.verified_at === null ? (
                <Tag color="error" icon={<ExclamationCircleOutlined />}>
                  未核实
                </Tag>
              ) : (
                <Tag color="success" icon={<CheckCircleOutlined />}>
                  已核实 {formatDate(entry.verified_at)}
                </Tag>
              ),
          },
          {
            title: '类别',
            dataIndex: 'category',
            width: 120,
            render: (category: PolicyCategory) => POLICY_CATEGORY_LABELS[category],
          },
          {
            title: '内容与来源',
            render: (_, entry) => (
              <Space direction="vertical" size={4} style={{ width: '100%' }}>
                <div style={{ whiteSpace: 'pre-wrap' }}>{entry.content}</div>
                <Typography.Text type="secondary">
                  来源：
                  <a
                    href={entry.source_url}
                    target="_blank"
                    rel="noreferrer"
                    style={{ wordBreak: 'break-all' }}
                  >
                    {entry.source_url}
                  </a>
                </Typography.Text>
              </Space>
            ),
          },
          {
            title: '操作',
            width: 130,
            render: (_, entry) => (
              <Space direction="vertical" size={4}>
                {entry.verified_at === null && (
                  <Button
                    size="small"
                    type="primary"
                    loading={verify.isPending && verify.variables === entry.id}
                    onClick={() => verify.mutate(entry.id)}
                  >
                    标为已核实
                  </Button>
                )}
                <Space>
                  <Button size="small" onClick={() => open(entry)}>
                    编辑
                  </Button>
                  <Popconfirm
                    title="删除这条政策条目？"
                    description="删除后不能恢复。"
                    okText="确认删除"
                    cancelText="取消"
                    onConfirm={() => remove.mutate(entry.id)}
                  >
                    <Button size="small" danger>
                      删除
                    </Button>
                  </Popconfirm>
                </Space>
              </Space>
            ),
          },
        ]}
      />

      <Modal
        open={editing !== null}
        title={editing === 'new' ? '新增政策条目' : '编辑政策条目'}
        okText="保存"
        cancelText="取消"
        width={720}
        confirmLoading={save.isPending}
        onCancel={() => setEditing(null)}
        onOk={() => form.submit()}
        destroyOnHidden
      >
        <Form
          form={form}
          layout="vertical"
          onFinish={(v) =>
            save.mutate({
              category: v.category,
              content: v.content.trim(),
              source_url: v.source_url.trim(),
            })
          }
        >
          {editing === 'new' ? (
            <Alert
              type="info"
              showIcon
              style={{ marginBottom: 16 }}
              message="新条目保存后是未核实状态，对照来源确认后再点“标为已核实”。"
            />
          ) : (
            <Alert
              type={editingVerified ? 'warning' : 'info'}
              showIcon
              style={{ marginBottom: 16 }}
              message="修改内容或来源链接后，条目会变回未核实，需要重新核实。"
            />
          )}
          <Form.Item
            name="category"
            label="类别"
            rules={[{ required: true, message: '请选择类别' }]}
          >
            <Radio.Group options={options(POLICY_CATEGORY_LABELS)} />
          </Form.Item>
          <Form.Item
            name="content"
            label="内容"
            rules={[{ required: true, whitespace: true, message: '内容不能为空' }]}
          >
            <Input.TextArea autoSize={{ minRows: 6, maxRows: 16 }} />
          </Form.Item>
          <Form.Item
            name="source_url"
            label="来源链接"
            required
            extra="只采信官方来源：美国国务院、美国驻华使领馆、官方签证信息网站、EVUS 官网。"
            validateTrigger="onBlur"
            rules={[
              {
                validator: async (_, value?: string) => {
                  if (!value || !value.trim()) {
                    throw new Error('来源链接必须填写：政策条目要能追溯到官方原文')
                  }
                  if (!isValidSourceUrl(value)) {
                    throw new Error('来源链接不是合法网址，应以 http:// 或 https:// 开头并带域名')
                  }
                },
              },
            ]}
          >
            <Input placeholder="https://" />
          </Form.Item>
          {save.error && <Alert type="error" showIcon message={errorMessage(save.error)} />}
        </Form>
      </Modal>
    </Space>
  )
}
