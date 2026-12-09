import { useQuery } from '@tanstack/react-query'
import { Alert, Button, List, Modal, Tag } from 'antd'
import { useState } from 'react'
import { api, errorMessage } from '../../api/client'
import MaterialDrawer from './MaterialDrawer'
import { dateTime, fileUrl, keys } from './shared'
import type { MaterialOut, MaterialVersions } from './shared'

/** 一份材料的全部版本。旧版本的文件和抽取结果都能看。 */
export default function VersionsModal(props: { materialId: string | null; onClose: () => void }) {
  const { materialId } = props
  const [viewing, setViewing] = useState<MaterialOut | null>(null)
  const versions = useQuery({
    queryKey: keys.versions(materialId ?? ''),
    queryFn: () => api<MaterialVersions>(`/api/materials/${materialId}/versions`),
    enabled: materialId !== null,
  })

  return (
    <Modal
      title="历史版本"
      open={materialId !== null}
      footer={null}
      onCancel={props.onClose}
      destroyOnHidden
    >
      {versions.error && <Alert type="error" showIcon message={errorMessage(versions.error)} />}
      <List
        loading={versions.isLoading}
        dataSource={versions.data?.items ?? []}
        renderItem={(v) => (
          <List.Item
            actions={[
              <a key="file" href={fileUrl(v.file.id)} target="_blank" rel="noreferrer">
                打开文件
              </a>,
              <Button key="view" type="link" size="small" onClick={() => setViewing(v)}>
                查看抽取结果
              </Button>,
            ]}
          >
            <List.Item.Meta
              title={
                <>
                  第 {v.version} 版 {v.is_current && <Tag color="blue">当前</Tag>}
                </>
              }
              description={`${v.file.filename}，上传于 ${dateTime(v.created_at)}`}
            />
          </List.Item>
        )}
      />
      <MaterialDrawer material={viewing} onClose={() => setViewing(null)} />
    </Modal>
  )
}
