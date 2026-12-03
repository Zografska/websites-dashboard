/** The dashboard guide (Italian, the same for every firm), served from public/docs/. */
export const GUIDE_URL = `${import.meta.env.BASE_URL}docs/guida-alla-dashboard.pdf`
export const GUIDE_FILENAME = 'Guida alla dashboard.pdf'

/** Router state carried by links to the methodology, so it can link back to where the reader came from. */
export type MethodologyFrom = { from?: string } | null
