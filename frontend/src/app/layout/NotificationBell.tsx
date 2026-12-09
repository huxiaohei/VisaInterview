import { BellOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Badge, Button, Empty, List, Popover, Typography } from 'antd'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../../api/client'
import type { components } from '../../api/schema'

type NotificationPage = components['schemas']['NotificationPage']
type Notification = components['schemas']['NotificationOut']

/** 功能模块做完一件会产生通知的事后，可以 invalidateQueries 这个 key 让铃铛立刻刷新。 */
// oxlint-disable-next-line react/only-export-components
export const NOTIFICATIONS_QUERY_KEY = ['notifications'] as const

const REFRESH_MS = 15_000

export default function NotificationBell() {
  const [open, setOpen] = useState(false)
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { data } = useQuery({
    queryKey: NOTIFICATIONS_QUERY_KEY,
    queryFn: () => api<NotificationPage>('/api/notifications?limit=20'),
    refetchInterval: REFRESH_MS,
  })
  const markRead = useMutation({
    mutationFn: (id: string) => api(`/api/notifications/${id}/read`, { method: 'POST' }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: NOTIFICATIONS_QUERY_KEY }),
  })

  const unread = data?.unread_count ?? 0
  const items = data?.items ?? []

  function onItemClick(n: Notification) {
    if (!n.read_at) markRead.mutate(n.id)
    setOpen(false)
    if (n.link) navigate(n.link)
  }

  const content =
    items.length === 0 ? (
      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无通知" />
    ) : (
      <List
        style={{ width: 340, maxHeight: 420, overflowY: 'auto' }}
        dataSource={items}
        renderItem={(n) => (
          <List.Item
            onClick={() => onItemClick(n)}
            style={{ cursor: 'pointer', alignItems: 'flex-start' }}
          >
            <List.Item.Meta
              avatar={<Badge status={n.read_at ? 'default' : 'processing'} />}
              title={<Typography.Text strong={!n.read_at}>{n.title}</Typography.Text>}
              description={
                <>
                  {n.body && <div>{n.body}</div>}
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {new Date(n.created_at).toLocaleString('zh-CN')}
                  </Typography.Text>
                </>
              }
            />
          </List.Item>
        )}
      />
    )

  return (
    <Popover
      title="通知"
      trigger="click"
      placement="bottomRight"
      open={open}
      onOpenChange={setOpen}
      content={content}
    >
      <Badge count={unread} size="small" offset={[-4, 4]}>
        <Button
          type="text"
          shape="circle"
          icon={<BellOutlined />}
          aria-label={unread > 0 ? `通知，${unread} 条未读` : '通知，没有未读'}
        />
      </Badge>
    </Popover>
  )
}
