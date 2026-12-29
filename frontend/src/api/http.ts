import axios, { type AxiosRequestConfig } from 'axios'
import { ElMessage } from 'element-plus'

const client = axios.create({ baseURL: '', timeout: 120000 })

// 响应拦截器已把 AxiosResponse 解包成 response.data，这里把返回类型同步声明为解包后的 Promise<T>，
// 避免调用方拿到的仍是 AxiosResponse 类型（运行时本来就是 data）。
interface Http {
  get<T = any>(url: string, config?: AxiosRequestConfig): Promise<T>
  post<T = any>(url: string, data?: any, config?: AxiosRequestConfig): Promise<T>
  put<T = any>(url: string, data?: any, config?: AxiosRequestConfig): Promise<T>
  patch<T = any>(url: string, data?: any, config?: AxiosRequestConfig): Promise<T>
  delete<T = any>(url: string, config?: AxiosRequestConfig): Promise<T>
}

client.interceptors.response.use(
  (response) => response.data,
  (error) => {
    const detail = error.response?.data?.detail
    const message = typeof detail === 'string' ? detail : detail?.map((d: any) => d.msg).join('；') || error.message || '请求失败'
    ElMessage.error(message)
    return Promise.reject(new Error(message))
  }
)

export default client as unknown as Http
