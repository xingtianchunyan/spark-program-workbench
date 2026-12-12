import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { ccc } from "@ckb-ccc/shell";

const verifier = fileURLToPath(new URL("../../../spark_web/wallet-auth-verify.cjs", import.meta.url));

function run(payload) {
  return spawnSync(process.execPath, [verifier], {
    input: JSON.stringify(payload), encoding: "utf8", timeout: 5000,
  });
}

for (const [network, Client] of [
  ["mainnet", ccc.ClientPublicMainnet],
  ["testnet", ccc.ClientPublicTestnet],
]) {
  test(`CCC verifies a ${network} signature only for its address and challenge`, async () => {
    const client = Client.open({ urls: ["https://example.invalid/"] });
    try {
      const signer = new ccc.SignerCkbPrivateKey(client.value, "01".repeat(32));
      const differentSigner = new ccc.SignerCkbPrivateKey(client.value, "02".repeat(32));
      const address = await signer.getRecommendedAddress();
      const message = "Spark committee sign-in challenge";
      const signature = await signer.signMessage(message);
      const payload = { address, message, signature, network };
      const result = run(payload);
      assert.equal(result.status, 0, result.stderr);
      assert.equal(result.stdout, "verified\n");
      assert.equal(run({ ...payload, address: await differentSigner.getRecommendedAddress() }).status, 1);
      assert.equal(run({ ...payload, message: message + "!" }).status, 1);
      assert.equal(run({ ...payload, network: network === "mainnet" ? "testnet" : "mainnet" }).status, 1);
    } finally {
      await client.dispose();
    }
  });
}
