import { useEffect } from 'react'
import { Link, useLocation } from 'react-router'
import { MarkdownArticle } from '@/components/MarkdownArticle'
import mdEn from '@/content/METHODOLOGY.md?raw'
import mdIt from '@/content/METHODOLOGY.it.md?raw'
import { PER_FIRM } from '@/data/DataProvider'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'
import { useLocale, useT } from '@/i18n/context'
import type { Locale } from '@/i18n/messages'
import { analytics } from '@/lib/analytics'
import type { MethodologyFrom } from '@/lib/guide'
import { cleanMethodology } from '@/lib/methodology'

const CONTENT: Record<Locale, string> = { en: cleanMethodology(mdEn), it: cleanMethodology(mdIt) }

export default function Methodology() {
  const t = useT()
  const { locale } = useLocale()
  useDocumentTitle(t.nav.methodology)
  useEffect(() => {
    analytics.setMethodology(true)
    return () => analytics.setMethodology(false)
  }, [])
  // Back to the page that linked here. In per-firm mode there is no home page without one: a
  // methodology opened directly shows no back link.
  const from = (useLocation().state as MethodologyFrom)?.from
  const back = from?.startsWith('/') ? from : PER_FIRM ? null : '/'
  const backLink =
    back === null ? null : (
      <Link to={back} className="text-sm text-muted-foreground hover:text-foreground" data-testid="methodology-back">
        {back.startsWith('/firm/') ? t.methodologyPage.backToReport : t.methodologyPage.backHome}
      </Link>
    )
  return (
    <div className="space-y-4">
      {backLink}
      <MarkdownArticle>{CONTENT[locale]}</MarkdownArticle>
      {backLink && <div className="border-t pt-4">{backLink}</div>}
    </div>
  )
}
