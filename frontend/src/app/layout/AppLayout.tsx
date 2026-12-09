import { Layout, Menu } from 'antd'
import { Outlet, useLocation, useNavigate } from 'react-router-dom'
import { navItems } from '../features'
import type { FeatureDef } from '../features'
import NotificationBell from './NotificationBell'

function activeKey(pathname: string, paths: string[]): string | undefined {
  // 选中与当前地址匹配的最长的导航路径
  return paths
    .filter((p) => (p === '/' ? pathname === '/' : pathname === p || pathname.startsWith(`${p}/`)))
    .sort((a, b) => b.length - a.length)[0]
}

export default function AppLayout(props: { features: FeatureDef[] }) {
  const navigate = useNavigate()
  const location = useLocation()
  const nav = navItems(props.features)
  const selected = activeKey(
    location.pathname,
    nav.map((n) => n.path),
  )

  return (
    <Layout style={{ minHeight: '100%' }}>
      <Layout.Sider theme="light" width={208} style={{ borderRight: '1px solid #f0f0f0' }}>
        <div style={{ padding: '18px 24px', fontWeight: 600, fontSize: 16 }}>签证面签准备</div>
        <nav aria-label="主导航">
          <Menu
            mode="inline"
            style={{ borderRight: 0 }}
            selectedKeys={selected ? [selected] : []}
            items={nav.map((n) => ({ key: n.path, label: n.label }))}
            onClick={({ key }) => navigate(key)}
          />
        </nav>
      </Layout.Sider>
      <Layout>
        <Layout.Header
          style={{
            background: '#fff',
            padding: '0 24px',
            display: 'flex',
            justifyContent: 'flex-end',
            alignItems: 'center',
            borderBottom: '1px solid #f0f0f0',
          }}
        >
          <NotificationBell />
        </Layout.Header>
        <Layout.Content style={{ padding: 24 }}>
          <Outlet />
        </Layout.Content>
      </Layout>
    </Layout>
  )
}
