import { Card, Tabs } from 'antd'
import CompanyTab from './CompanyTab'
import PolicyTab from './PolicyTab'

export default function KnowledgePage() {
  return (
    <Card title="资料库">
      <Tabs
        defaultActiveKey="company"
        items={[
          { key: 'company', label: '公司资料', children: <CompanyTab /> },
          { key: 'policy', label: '政策条目', children: <PolicyTab /> },
        ]}
      />
    </Card>
  )
}
