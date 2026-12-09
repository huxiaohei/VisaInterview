import { Card, Empty } from 'antd'

/** 默认首页。个案模块上线后用自己的 index 路由替换它。 */
export default function HomePage() {
  return (
    <Card>
      <Empty description="暂无个案" />
    </Card>
  )
}
