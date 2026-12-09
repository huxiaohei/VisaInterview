import { PlusOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Form, Input, Modal, Popconfirm, Radio, Select, Space, Table, Tag } from 'antd'
import { Typography } from 'antd'
import { useState } from 'react'
import { api, errorMessage } from '../../api/client'
import type { components } from '../../api/schema'
import { COMPANY_TYPE_LABELS, type CompanyEntryType, options } from './labels'

type CompanyEntry = components['schemas']['CompanyEntryOut']
type CompanyEntryIn = components['schemas']['CompanyEntryIn']
type CompanyPage = components['schemas']['Page_CompanyEntryOut_']

const QUERY_KEY = ['knowledge', 'company-entries']
const BASE = '/api/knowledge/company-entries'

export default function CompanyTab() {
  const queryClient = useQueryClient()
  const [typeFilter, setTypeFilter] = useState<CompanyEntryType | undefined>()
  // null：没开编辑框；'new'：新增；否则是正在改的条目
  const [editing, setEditing] = useState<CompanyEntry | 'new' | null>(null)
  const [form] = Form.useForm<CompanyEntryIn>()

  const list = useQuery({ queryKey: QUERY_KEY, queryFn: () => api<CompanyPage>(BASE) })
  const refresh = () => queryClient.invalidateQueries({ queryKey: QUERY_KEY })

  const save = useMutation({
    mutationFn: (body: CompanyEntryIn) =>
      editing !== null && editing !== 'new'
        ? api<CompanyEntry>(`${BASE}/${editing.id}`, { method: 'PUT', json: body })
        : api<CompanyEntry>(BASE, { method: 'POST', json: body }),
    onSuccess: () => {
      setEditing(null)
      return refresh()
    },
  })
  const remove = useMutation({
    mutationFn: (id: string) => api(`${BASE}/${id}`, { method: 'DELETE' }),
    onSuccess: refresh,
  })

  const open = (target: CompanyEntry | 'new') => {
    save.reset()
    form.resetFields()
    if (target !== 'new') {
      form.setFieldsValue({
        type: target.type,
        title: target.title,
        content_zh: target.content_zh,
        content_en: target.content_en,
      })
    } else if (typeFilter) {
      form.setFieldsValue({ type: typeFilter })
    }
    setEditing(target)
  }

  const items = (list.data?.items ?? []).filter((e) => !typeFilter || e.type === typeFilter)

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
        公司的统一口径，所有个案共用，保存后立即生效。内容必须如实反映公司业务。
      </Typography.Paragraph>
      <Space wrap>
        <Select
          allowClear
          placeholder="全部类型"
          style={{ width: 200 }}
          value={typeFilter}
          onChange={(v) => setTypeFilter(v)}
          options={options(COMPANY_TYPE_LABELS)}
        />
        <Button type="primary" icon={<PlusOutlined />} onClick={() => open('new')}>
          新增公司资料
        </Button>
      </Space>
      {(list.error || remove.error) && (
        <Alert type="error" showIcon message={errorMessage(list.error ?? remove.error)} />
      )}
      <Table<CompanyEntry>
        rowKey="id"
        loading={list.isLoading}
        dataSource={items}
        pagination={false}
        locale={{ emptyText: '还没有公司资料' }}
        columns={[
          {
            title: '类型',
            dataIndex: 'type',
            width: 130,
            render: (type: CompanyEntryType) => <Tag>{COMPANY_TYPE_LABELS[type]}</Tag>,
          },
          { title: '标题', dataIndex: 'title', width: 220 },
          {
            title: '中文内容',
            dataIndex: 'content_zh',
            render: (text: string) => <div style={{ whiteSpace: 'pre-wrap' }}>{text}</div>,
          },
          {
            title: '英文内容',
            dataIndex: 'content_en',
            render: (text: string) => <div style={{ whiteSpace: 'pre-wrap' }}>{text}</div>,
          },
          {
            title: '操作',
            width: 130,
            render: (_, entry) => (
              <Space>
                <Button size="small" onClick={() => open(entry)}>
                  编辑
                </Button>
                <Popconfirm
                  title="删除这条公司资料？"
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
            ),
          },
        ]}
      />

      <Modal
        open={editing !== null}
        title={editing === 'new' ? '新增公司资料' : '编辑公司资料'}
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
              type: v.type,
              title: v.title.trim(),
              content_zh: (v.content_zh ?? '').trim(),
              content_en: (v.content_en ?? '').trim(),
            })
          }
        >
          <Form.Item name="type" label="类型" rules={[{ required: true, message: '请选择类型' }]}>
            <Radio.Group options={options(COMPANY_TYPE_LABELS)} />
          </Form.Item>
          <Form.Item
            name="title"
            label="标题"
            rules={[{ required: true, whitespace: true, message: '标题不能为空' }]}
          >
            <Input maxLength={200} />
          </Form.Item>
          <Form.Item name="content_zh" label="中文内容">
            <Input.TextArea autoSize={{ minRows: 4, maxRows: 12 }} />
          </Form.Item>
          <Form.Item name="content_en" label="英文内容">
            <Input.TextArea autoSize={{ minRows: 4, maxRows: 12 }} />
          </Form.Item>
          {save.error && <Alert type="error" showIcon message={errorMessage(save.error)} />}
        </Form>
      </Modal>
    </Space>
  )
}
