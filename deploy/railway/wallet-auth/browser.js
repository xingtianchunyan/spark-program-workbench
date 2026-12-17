import { ccc } from "@ckb-ccc/connector";

const supportedSigners = new Set([
  ccc.SignerSignType.CkbSecp256k1,
  ccc.SignerSignType.JoyId,
]);

export function connectWallet({ button, request, network, fail, complete }) {
  const testnet = network === "testnet";
  const Client = testnet ? ccc.ClientPublicTestnet : ccc.ClientPublicMainnet;
  const prefix = testnet ? "ckt" : "ckb";
  const client = Client.open({
    urls: [`https://${network}.ckb.dev/`, `https://${network}.ckbapp.dev/`],
  });
  const picker = document.createElement("dialog");
  picker.className = "wallet-picker";
  picker.setAttribute("aria-label", "选择 CKB 钱包");
  const dismiss = document.createElement("button");
  dismiss.type = "button";
  dismiss.className = "wallet-picker-dismiss";
  dismiss.textContent = "返回";
  const connector = document.createElement("ccc-connector");
  connector.tabIndex = -1;
  connector.client = client.value;
  connector.name = "Spark Program Workbench";
  connector.locale = "zh-Hans";
  connector.hideKhie = false;

  let connection;
  let closed = false;

  const close = () => {
    if (closed) return;
    closed = true;
    picker.close();
    picker.remove();
    void connection?.dispose().catch(() => {});
    void client.dispose().catch(() => {});
  };

  connector.addEventListener("close", event => {
    if (closed || event.target !== connector) return;
    // CCC closes the picker before it emits the successful connection event.
    event.stopPropagation();
    picker.close();
    if (!connection) {
      button.disabled = false;
      button.focus();
    }
  });
  dismiss.onclick = picker.oncancel = event => {
    event.preventDefault();
    close();
    button.disabled = false;
    button.focus();
  };
  connector.addEventListener("select-client", event => {
    connector.client = event.client;
  });
  connector.addEventListener("connection", async event => {
    if (!event.connectionOwner || closed || connection) return;
    event.stopPropagation();
    connection = event.connectionOwner.map(value => value);
    // A restored CCC session may not emit the usual close event.
    picker.close();
    button.disabled = true;
    button.textContent = "正在准备登录消息…";
    try {
      const signer = connection.value.signerInfo.signer;
      if (signer.client.addressPrefix !== prefix || !supportedSigners.has(signer.signType)) {
        throw new Error("请选择与所选网络一致、支持 CKB 消息签名的钱包");
      }
      const address = await signer.getRecommendedAddress();
      if (closed) return;
      const { message } = await request("/api/login/wallet/challenge", {
        method: "POST", body: JSON.stringify({ address }),
      });
      if (closed) return;
      button.textContent = "签名并登录";
      button.disabled = false;
      button.onclick = async () => {
        button.disabled = true;
        try {
          const signature = await signer.signMessage(message);
          if (closed) return;
          const session = await request("/api/login/wallet", {
            method: "POST", body: JSON.stringify({ signature }),
          });
          if (!closed) complete(session);
        } catch (error) {
          if (!closed) fail(error);
        }
      };
      button.focus();
    } catch (error) {
      if (!closed) fail(error);
    }
  });

  picker.append(connector, dismiss);
  document.body.append(picker);
  picker.showModal();
  connector.focus();
  // CCC 2.4 exposes theme variables but no panel part for the outer border.
  // Keep the theme functional even if its shadow markup changes.
  connector.updateComplete.then(() => {
    if (!closed) connector.shadowRoot?.querySelector(".main")?.part.add("panel");
  });
  return { close };
}
