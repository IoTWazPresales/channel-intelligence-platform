import { redirect } from 'next/navigation';

import { cporPaymentImportHref } from '@/features/promotions-funding/cporImportLinks';

/**
 * Former payment-evidence import page. CPOR payment evidence is an Import Centre import
 * (Warren 11 Dec 2026): this route redirects there with the type selected, keeping `?code=`.
 */
export default async function CporPaymentEvidenceImportRedirect({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const sp = await searchParams;
  const code = Array.isArray(sp.code) ? sp.code[0] : sp.code;
  redirect(cporPaymentImportHref(code));
}
