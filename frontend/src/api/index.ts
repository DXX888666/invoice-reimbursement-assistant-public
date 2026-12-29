import http from './http'

export const getHealth = () => http.get('/api/v1/health')
export const getStats = () => http.get('/api/v1/dashboard/stats')

export const listBatches = () => http.get('/api/v1/batches')
export const getBatch = (id: number) => http.get(`/api/v1/batches/${id}`)
export const createBatch = (data: any) => http.post('/api/v1/batches', data)
export const updateBatch = (id: number, data: any) => http.put(`/api/v1/batches/${id}`, data)
export const deleteBatch = (id: number) => http.delete(`/api/v1/batches/${id}`)

export const uploadInvoices = (id: number, files: File[]) => {
  const fd = new FormData()
  files.forEach((f) => fd.append('files', f))
  return http.post(`/api/v1/batches/${id}/invoices`, fd)
}
export const extractBatch = (id: number) => http.post(`/api/v1/batches/${id}/extract`)
export const extractInvoice = (id: number, method = 'auto') => http.post(`/api/v1/invoices/${id}/extract`, null, { params: { method } })
export const updateInvoice = (id: number, data: any) => http.patch(`/api/v1/invoices/${id}`, data)
export const deleteInvoice = (id: number) => http.delete(`/api/v1/invoices/${id}`)

export const startAudit = (id: number, planner?: string) => http.post(`/api/v1/audit/${id}/start`, { planner: planner || null })
export const getAudit = (batchId: number) => http.get(`/api/v1/audit/batch/${batchId}`)
export const createReview = (data: any) => http.post('/api/v1/reviews', data)
export const listReviews = (recordId: number) => http.get('/api/v1/reviews', { params: { record_id: recordId } })
export const listRuns = (batchId?: number) => http.get('/api/v1/agent/runs', { params: { batch_id: batchId } })
export const getRun = (id: number) => http.get(`/api/v1/agent/runs/${id}`)
export const getTools = () => http.get('/api/v1/agent/tools')

export const reportSummary = (id: number) => http.get(`/api/v1/reports/${id}/summary`)
export const download = (url: string) => window.open(url, '_blank')
