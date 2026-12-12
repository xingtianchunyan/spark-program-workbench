import { ccc } from "@ckb-ccc/connector";

const supportedSigners = new Set([
  ccc.SignerSignType.CkbSecp256k1,
  ccc.SignerSignType.JoyId,
]);

export function connectWallet({ dialog, button, request, network, fail, complete }) {
  const testnet = network === "testnet";
  const Client = testnet ? ccc.ClientPublicTestnet : ccc.ClientPublicMainnet;
  const prefix = testnet ? "ckt" : "ckb";
  const client = Client.open({
    urls: [`https://${network}.ckb.dev/`, `https://${network}.ckbapp.dev/`],
  });
  const connector = document.createElement("ccc-connector");
  connector.client = client.value;
  connector.name = "Spark Program Workbench";
  connector.locale = "zh-Hans";
  connector.hideKhie = true;

  let connection;
  let selection;
  let closed = false;

  const close = () => {
    if (closed) return;
    closed = true;
    connector.remove();
    void connection?.dispose().catch(() => {});
    void client.dispose().catch(() => {});
  };

  connector.addEventListener("close", event => {
    if (event.target !== connector) return;
    // CCC closes the picker before it emits the successful connection event.
    event.stopPropagation();
    connector.style.display = "none";
    button.disabled = false;
  });
  connector.addEventListener("select-client", event => {
    connector.client = event.client;
  });
  connector.addEventListener("connection", async event => {
    if (!event.connectionOwner || closed || connection) return;
    event.stopPropagation();
    connection = event.connectionOwner.map(value => value);
    button.disabled = true;
    try {
      const signer = connection.value.signerInfo.signer;
      if (signer.client.addressPrefix !== prefix || !supportedSigners.has(signer.signType)) {
        throw new Error("请选择与试站网络一致、支持消息签名的 CKB 钱包");
      }
      const address = await signer.getRecommendedAddress();
      const { message } = await request("/api/login/wallet/challenge", {
        method: "POST", body: JSON.stringify({ address }),
      });
      if (closed) return;
      selection = { signer, message };
      button.textContent = "签名并登录";
      button.disabled = false;
    } catch (error) {
      if (!closed) fail(error);
    }
  });

  button.onclick = async () => {
    button.disabled = true;
    if (!selection) {
      connector.style.display = "";
      return;
    }
    try {
      const signature = await selection.signer.signMessage(selection.message);
      if (closed) return;
      complete(await request("/api/login/wallet", {
        method: "POST", body: JSON.stringify({ signature }),
      }));
    } catch (error) {
      if (!closed) fail(error);
    }
  };

  dialog.append(connector);
  return { close };
}
