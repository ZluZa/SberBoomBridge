import AppKit
import WebKit
import Security
import CryptoKit

// The parent supplies an OAuth URL and the public root, never a password.
struct Launch: Decodable {
    let url: URL
    let anchor: Data
}

let expectedHash = "d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31"
let bank = "online.sberbank.ru"
let pages: Set<String> = [bank, "id.sber.ru"]
let bankTLS: Set<String> = [bank, "cms-res-web.online.sberbank.ru",
                             "esa-res.online.sberbank.ru", "sve.online.sberbank.ru"]
let smoke = CommandLine.arguments.contains("--check")

func matches(_ url: URL, _ key: String, _ value: String) -> Bool {
    let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
    return items.filter { $0.name == key }.map { $0.value } == [value]
}

func securePage(_ url: URL) -> Bool {
    url.scheme == "https" && pages.contains(url.host ?? "") && (url.port ?? 443) == 443
        && url.user == nil && url.password == nil
}

guard let input = try? JSONDecoder().decode(Launch.self, from: FileHandle.standardInput.readDataToEndOfFile()),
      securePage(input.url), input.url.host == bank,
      input.url.path == "/CSAFront/oidc/authorize.do",
      matches(input.url, "redirect_uri", "companionapp://host"),
      matches(input.url, "response_type", "code"),
      matches(input.url, "code_challenge_method", "S256"),
      matches(input.url, "scope", "openid"),
      SHA256.hash(data: input.anchor).map({String(format:"%02x", $0)}).joined() == expectedHash,
      let anchor = SecCertificateCreateWithData(nil, input.anchor as CFData)
else { exit(10) }

@MainActor
final class Login: NSObject, NSApplicationDelegate, WKNavigationDelegate, NSWindowDelegate {
    let input: Launch
    let anchor: SecCertificate
    init(_ input: Launch, _ anchor: SecCertificate) {
        self.input = input
        self.anchor = anchor
        super.init()
    }
    var window: NSWindow!
    var view: WKWebView!
    var checked = false
    var ended = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        view = WKWebView(frame: .zero, configuration: config)
        view.navigationDelegate = self
        window = NSWindow(contentRect: NSRect(x:0,y:0,width:880,height:720),
                          styleMask: [.titled,.closable,.resizable,.miniaturizable],
                          backing:.buffered,defer:false)
        window.title = "SberBoom Bridge   ·   Сбер ID"
        window.contentView = view
        window.delegate = self
        window.center()
        if !smoke {
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps:true)
        }
        view.load(URLRequest(url:input.url,cachePolicy:.reloadIgnoringLocalCacheData,timeoutInterval:35))
        DispatchQueue.main.asyncAfter(deadline:.now() + (smoke ? 35 : 300)) { self.finish(11) }
    }

    func finish(_ code: Int32, _ redirect: URL? = nil) {
        guard !ended else { return }
        ended = true
        if let redirect, !smoke {
            FileHandle.standardOutput.write(Data(redirect.absoluteString.utf8))
        }
        exit(code)
    }

    func windowWillClose(_ notification:Notification) { finish(12) }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else {decisionHandler(.cancel); return}
        if url.scheme == "companionapp" {
            let fromBank = action.sourceFrame.isMainFrame && pages.contains(action.sourceFrame.securityOrigin.host)
            decisionHandler(.cancel)
            if fromBank && url.host == "host" && url.user == nil && url.password == nil
                && url.port == nil && url.path.isEmpty && url.absoluteString.utf8.count <= 8192 {
                finish(0,url)
            }
            return
        }
        if action.targetFrame?.isMainFrame == false {
            decisionHandler(["https","about","data","blob"].contains(url.scheme ?? "") ? .allow : .cancel)
            return
        }
        guard securePage(url) else {
            if smoke { print("Blocked navigation:",url.host ?? "-") }
            decisionHandler(.cancel)
            return
        }
        if action.targetFrame == nil {
            decisionHandler(.cancel)
            if action.sourceFrame.isMainFrame { webView.load(action.request) }
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didReceive challenge: URLAuthenticationChallenge,
                 completionHandler: @escaping (URLSession.AuthChallengeDisposition,URLCredential?) -> Void) {
        let server = challenge.protectionSpace
        let host = server.host.lowercased()
        guard server.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              server.protocol == "https", server.port == 443, bankTLS.contains(host),
              let trust = server.serverTrust else {
            if smoke { print("System trust:",host) }
            completionHandler(.performDefaultHandling,nil)
            return
        }
        // Keep WebKit's checks and add explicit TLS hostname verification.
        // Set anchors only for this challenge. No Keychain operations.
        let policy = SecPolicyCreateSSL(true,host as CFString)
        var err: CFError?
        guard SecTrustSetAnchorCertificates(trust,[anchor] as CFArray) == errSecSuccess,
              SecTrustSetAnchorCertificatesOnly(trust,true) == errSecSuccess,
              SecTrustEvaluateWithError(trust,&err),
              let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate] else {
            if smoke {print("Trust rejected:",host,err.map {CFErrorGetCode($0)} ?? 0)}
            completionHandler(.cancelAuthenticationChallenge,nil)
            return
        }
        var check: SecTrust?
        guard SecTrustCreateWithCertificates(chain as CFArray,policy,&check) == errSecSuccess,
              let check, SecTrustSetAnchorCertificates(check,[anchor] as CFArray) == errSecSuccess,
              SecTrustSetAnchorCertificatesOnly(check,true) == errSecSuccess,
              SecTrustEvaluateWithError(check,nil) else {
            completionHandler(.cancelAuthenticationChallenge,nil)
            return
        }
        if smoke { print("Verified:",host) }
        completionHandler(.useCredential, URLCredential(trust:trust))
    }

    func webView(_ webView:WKWebView, didFinish navigation:WKNavigation!) {
        guard let url = webView.url, securePage(url) else {return}
        window.title = "SberBoom Bridge   ·   Вход через Сбер ID   ·   https://" + (url.host ?? "")
        if smoke && !checked {
            checked = true
            DispatchQueue.main.asyncAfter(deadline:.now()+4) {
                // In the isolated launch test only, check for rendered login elements.
                self.view.evaluateJavaScript("""
                  ({inputs:document.querySelectorAll('input').length,
                    phone:/телефон|номер/i.test(document.body.innerText),
                    unavailable:/не настроен|произошла ошибка|сервис недоступен/i.test(document.body.innerText),
                    login:/телефон|Войти|QR.код/i.test(document.body.innerText)})
                  """) { result,_ in
                    guard let info = result as? [String:Any] else {self.finish(16);return}
                    print("Rendered:",info)
                    let ok = info["login"] as? Bool == true && info["unavailable"] as? Bool == false
                    self.finish(ok ? 0 : 17)
                }
            }
        }
    }
    func fail(_ error: Error) {
        let code = (error as NSError).code
        if smoke { print("Navigation error:",code) }
        if code != NSURLErrorCancelled && code != 102 {finish(13)}
    }
    func webView(_ webView:WKWebView,didFailProvisionalNavigation navigation:WKNavigation!,withError error:Error){ fail(error) }
    func webView(_ webView:WKWebView,didFail navigation:WKNavigation!,withError error:Error){ fail(error) }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView){finish(14)}
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = Login(input,anchor)
    app.setActivationPolicy(smoke ? .prohibited : .regular)
    app.delegate = delegate
    withExtendedLifetime(delegate) { app.run() }
}
