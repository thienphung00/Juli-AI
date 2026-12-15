/**
 * The privacy policy and terms, linked where a seller signs in (Google or
 * email). Google's OAuth policy requires the privacy policy to be prominently
 * reachable inside the app, not only on the marketing homepage. Both pages
 * live on the main domain, served by apps/landing. Copy: dictionary.md
 * `auth.consent` ("tiếp tục" since P34-F: the same screen signs in and signs up).
 */
import { PRIVACY_POLICY_URL, TERMS_OF_SERVICE_URL } from "../lib/privacy/legal-urls";

export { PRIVACY_POLICY_URL, TERMS_OF_SERVICE_URL };

export function LegalConsentNote() {
  return (
    <p className="auth-consent" data-testid="legal-consent-note">
      Bằng việc tiếp tục, bạn đồng ý với{" "}
      <a href={TERMS_OF_SERVICE_URL}>Điều khoản dịch vụ</a> và{" "}
      <a href={PRIVACY_POLICY_URL}>Chính sách bảo mật</a> của Juli.
    </p>
  );
}
