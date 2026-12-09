import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Alert, Checkbox, Form, Input, Modal, Radio } from 'antd'
import { api, errorMessage } from '../../api/client'
import { PURPOSES, keys } from './shared'
import type { CaseCreate, CaseOut } from './shared'

interface FormValues {
  applicant_name: string
  applicant_department?: string
  applicant_position?: string
  purposes: CaseCreate['purposes']
  planned_start?: string
  planned_end?: string
  is_first_time: boolean
  interview_city?: string
  interview_date?: string
}

/** 新建或修改个案。传了 editing 就是修改。 */
export default function CaseFormModal(props: {
  open: boolean
  editing?: CaseOut
  onClose: () => void
  onSaved: (saved: CaseOut) => void
}) {
  const { editing } = props
  const [form] = Form.useForm<FormValues>()
  const queryClient = useQueryClient()

  const save = useMutation({
    mutationFn: (v: FormValues) => {
      const json: CaseCreate = {
        applicant_name: v.applicant_name.trim(),
        applicant_department: v.applicant_department?.trim() ?? '',
        applicant_position: v.applicant_position?.trim() ?? '',
        purposes: v.purposes,
        planned_start: v.planned_start || null,
        planned_end: v.planned_end || null,
        is_first_time: v.is_first_time,
        interview_city: v.interview_city?.trim() || null,
        interview_date: v.interview_date || null,
      }
      return editing
        ? api<CaseOut>(`/api/cases/${editing.id}`, { method: 'PATCH', json })
        : api<CaseOut>('/api/cases', { method: 'POST', json })
    },
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: keys.cases })
      props.onSaved(saved)
    },
  })

  const initial: Partial<FormValues> = editing
    ? {
        applicant_name: editing.applicant_name,
        applicant_department: editing.applicant_department,
        applicant_position: editing.applicant_position,
        purposes: editing.purposes,
        planned_start: editing.planned_start ?? '',
        planned_end: editing.planned_end ?? '',
        is_first_time: editing.is_first_time,
        interview_city: editing.interview_city ?? '',
        interview_date: editing.interview_date ?? '',
      }
    : { purposes: [], is_first_time: true }

  return (
    <Modal
      title={editing ? '修改个案信息' : '新建个案'}
      open={props.open}
      okText="保存"
      cancelText="取消"
      confirmLoading={save.isPending}
      onOk={() => form.submit()}
      onCancel={props.onClose}
      afterOpenChange={(open) => {
        if (!open) save.reset()
      }}
      destroyOnHidden
    >
      <Form
        form={form}
        layout="vertical"
        preserve={false}
        initialValues={initial}
        onFinish={(v) => save.mutate(v)}
      >
        <Form.Item
          name="applicant_name"
          label="申请人姓名"
          rules={[{ required: true, whitespace: true, message: '请填写申请人姓名' }]}
        >
          <Input maxLength={100} />
        </Form.Item>
        <Form.Item name="applicant_department" label="部门">
          <Input maxLength={100} />
        </Form.Item>
        <Form.Item name="applicant_position" label="岗位">
          <Input maxLength={100} />
        </Form.Item>
        <Form.Item
          name="purposes"
          label="出行目的类型（可多选）"
          rules={[{ required: true, type: 'array', min: 1, message: '请至少选择一项出行目的' }]}
        >
          <Checkbox.Group options={PURPOSES} />
        </Form.Item>
        <Form.Item name="planned_start" label="计划出发日期">
          <Input type="date" />
        </Form.Item>
        <Form.Item
          name="planned_end"
          label="计划返回日期"
          dependencies={['planned_start']}
          rules={[
            ({ getFieldValue }) => ({
              validator: (_, end?: string) => {
                const start = getFieldValue('planned_start') as string | undefined
                return start && end && end < start
                  ? Promise.reject(new Error('返回日期不能早于出发日期'))
                  : Promise.resolve()
              },
            }),
          ]}
        >
          <Input type="date" />
        </Form.Item>
        <Form.Item name="is_first_time" label="是否首次申请美国签证">
          <Radio.Group
            options={[
              { value: true, label: '首签' },
              { value: false, label: '以前办过' },
            ]}
          />
        </Form.Item>
        <Form.Item name="interview_city" label="面签城市（可后补）">
          <Input maxLength={100} placeholder="如：广州" />
        </Form.Item>
        <Form.Item name="interview_date" label="面签日期（可后补）">
          <Input type="date" />
        </Form.Item>
      </Form>
      {save.error && <Alert type="error" showIcon message={errorMessage(save.error)} />}
    </Modal>
  )
}
