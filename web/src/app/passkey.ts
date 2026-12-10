/** Passkeys in the browser: turn the server's JSON options into a WebAuthn call and the result back into JSON.
 *  Newer browsers do the conversion themselves (parse…FromJSON / toJSON); older ones get it done here. */

type Json = Record<string, any>;   // eslint-disable-line @typescript-eslint/no-explicit-any

const b64urlToBuf = (s: string) => {
  const b = atob(s.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((s.length + 3) % 4));
  return Uint8Array.from(b, (c) => c.charCodeAt(0)).buffer;
};
const bufToB64url = (b: ArrayBuffer) =>
  btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

export function passkeysSupported() {
  return typeof window !== 'undefined' && !!window.PublicKeyCredential && !!navigator.credentials;
}

function toJSON(c: PublicKeyCredential): Json {
  const anyC = c as unknown as { toJSON?: () => Json };
  if (typeof anyC.toJSON === 'function') return anyC.toJSON();
  const r = c.response as AuthenticatorAttestationResponse & AuthenticatorAssertionResponse;
  const response: Json = { clientDataJSON: bufToB64url(r.clientDataJSON) };
  if ('attestationObject' in r && r.attestationObject) {
    response['attestationObject'] = bufToB64url(r.attestationObject);
    response['transports'] = r.getTransports?.() ?? [];
  } else {
    response['authenticatorData'] = bufToB64url(r.authenticatorData);
    response['signature'] = bufToB64url(r.signature);
    if (r.userHandle) response['userHandle'] = bufToB64url(r.userHandle);
  }
  return { id: c.id, rawId: bufToB64url(c.rawId), type: c.type, response,
           clientExtensionResults: c.getClientExtensionResults?.() ?? {}, authenticatorAttachment: c.authenticatorAttachment ?? undefined };
}

export async function createPasskey(o: Json): Promise<Json> {
  const P = PublicKeyCredential as unknown as { parseCreationOptionsFromJSON?: (x: Json) => PublicKeyCredentialCreationOptions };
  const publicKey = P.parseCreationOptionsFromJSON ? P.parseCreationOptionsFromJSON(o) : {
    ...o, challenge: b64urlToBuf(o['challenge']), user: { ...o['user'], id: b64urlToBuf(o['user'].id) },
    excludeCredentials: (o['excludeCredentials'] ?? []).map((c: Json) => ({ ...c, id: b64urlToBuf(c['id']) })),
  } as PublicKeyCredentialCreationOptions;
  const c = await navigator.credentials.create({ publicKey });
  if (!c) throw new Error('No passkey was made');
  return toJSON(c as PublicKeyCredential);
}

export async function getPasskey(o: Json): Promise<Json> {
  const P = PublicKeyCredential as unknown as { parseRequestOptionsFromJSON?: (x: Json) => PublicKeyCredentialRequestOptions };
  const publicKey = P.parseRequestOptionsFromJSON ? P.parseRequestOptionsFromJSON(o) : {
    ...o, challenge: b64urlToBuf(o['challenge']),
    allowCredentials: (o['allowCredentials'] ?? []).map((c: Json) => ({ ...c, id: b64urlToBuf(c['id']) })),
  } as PublicKeyCredentialRequestOptions;
  const c = await navigator.credentials.get({ publicKey });
  if (!c) throw new Error('No passkey was chosen');
  return toJSON(c as PublicKeyCredential);
}

/** What went wrong, in words. A cancelled or timed-out prompt says so instead of an error code. */
export function passkeyError(e: unknown): string {
  const n = (e as { name?: string })?.name;
  if (n === 'NotAllowedError' || n === 'AbortError') return 'Cancelled, or no passkey for this site on this device.';
  if (n === 'InvalidStateError') return 'This device already has a passkey for the dashboard.';
  if (n === 'SecurityError') return 'Passkeys only work on the dashboard’s own address (https).';
  return (e as { error?: { error?: string } })?.error?.error ?? (e as Error)?.message ?? String(e);
}
