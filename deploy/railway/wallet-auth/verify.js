import { readFileSync } from "node:fs";
import { ccc } from "@ckb-ccc/shell";
import { SigningAlg, verifyCredential } from "@joyid/ckb";

const networks = {
  mainnet: { client: ccc.ClientPublicMainnet, joyid: "https://api.joy.id/api/v1" },
  testnet: { client: ccc.ClientPublicTestnet, joyid: "https://api.testnet.joyid.dev/api/v1" },
};

async function verifyAddress(client, address, signature, joyid) {
  if (signature.signType === ccc.SignerSignType.CkbSecp256k1) {
    const signer = new ccc.SignerCkbPublicKey(client, signature.identity);
    return await signer.getRecommendedAddress() === address;
  }
  if (signature.signType !== ccc.SignerSignType.JoyId) return false;

  const { keyType, publicKey } = JSON.parse(signature.identity);
  if (!["main_key", "sub_key"].includes(keyType) ||
      !/^(?:[a-f0-9]{128}|[a-f0-9]{520})$/i.test(publicKey ?? "")) return false;

  const parsed = await ccc.Address.fromString(address, client);
  if (parsed.toString() !== address) return false;
  const { script } = parsed;
  const known = await client.getKnownScript(ccc.KnownScript.JoyId);
  if (script.codeHash !== known.codeHash || script.hashType !== known.hashType) return false;
  const alg = publicKey.length === 128 ? SigningAlg.ES256 : SigningAlg.RS256;
  return verifyCredential({ pubkey: publicKey, address, keyType, alg }, joyid);
}

async function verify({ address, message, signature, network }) {
  if (!Object.hasOwn(networks, network)) return false;
  const { client: Client, joyid } = networks[network];
  const client = Client.open({ urls: [`https://${network}.ckb.dev/`] });
  try {
    // The signature proves a public key. The address must independently belong to it.
    return await ccc.Signer.verifyMessage(message, signature) &&
      await verifyAddress(client.value, address, signature, joyid);
  } finally {
    await client.dispose();
  }
}

async function main() {
  try {
    if (await verify(JSON.parse(readFileSync(0, "utf8")))) {
      process.stdout.write("verified\n");
      return;
    }
  } catch {
    // The caller only needs a verification result, never wallet input or SDK details.
  }
  process.exitCode = 1;
}

void main();
