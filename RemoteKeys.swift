// Secrets are passed only through private stdin/stdout pipes.
import Foundation
import Security

guard CommandLine.arguments.count == 3 else { exit(2) }
let action = CommandLine.arguments[1]
let account = CommandLine.arguments[2]
let isLogin = account == "sber-id"
guard isLogin || account.range(of: "^[0-9a-f]{16}$", options: .regularExpression) != nil else { exit(2) }
let query: [String: Any] = [
    kSecClass as String: kSecClassGenericPassword,
    kSecAttrService as String: isLogin ? "SberBoom Bridge • Сбер ID" : "SberBoom Bridge • LAN",
    kSecAttrAccount as String: account
]
func finish(_ status: OSStatus) -> Never {
    if status == errSecItemNotFound { exit(3) }
    exit(status == errSecSuccess ? 0 : 1)
}
switch action {
case "load":
    var search = query
    search[kSecReturnData as String] = true
    search[kSecMatchLimit as String] = kSecMatchLimitOne
    var item: CFTypeRef?
    let status = SecItemCopyMatching(search as CFDictionary, &item)
    if status != errSecSuccess { finish(status) }
    guard let data = item as? Data else { exit(1) }
    FileHandle.standardOutput.write(data)
case "save":
    let data = FileHandle.standardInput.readDataToEndOfFile()
    guard !data.isEmpty, data.count <= 16384 else { exit(2) }
    let changes = [kSecValueData as String: data]
    let status = SecItemAdd(query.merging(changes) { _, rhs in rhs } as CFDictionary, nil)
    if status == errSecDuplicateItem {
        finish(SecItemUpdate(query as CFDictionary, changes as CFDictionary))
    }
    finish(status)
case "delete":
    finish(SecItemDelete(query as CFDictionary))
default:
    exit(2)
}
