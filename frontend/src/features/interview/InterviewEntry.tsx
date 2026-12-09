import { useSearchParams } from 'react-router-dom'
import InterviewPage from './InterviewPage'
import VoiceInterviewPage from './VoiceInterviewPage'

/** 模拟面签的入口：默认是语音版；地址后面加 ?text=1 进文字版（备用，语音用不了时用）。 */
export default function InterviewEntry() {
  const [params] = useSearchParams()
  return params.get('text') === '1' ? <InterviewPage /> : <VoiceInterviewPage />
}
