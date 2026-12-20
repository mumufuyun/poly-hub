import Foundation
import CryptoKit
import WebKit

// The window owns its transport. An update can replace only the UI, never
// the connection, the process, or a running worker's protocol.
struct NativeManifest: Codable {
    let format: Int
    let version: String
    let sha256: String
    let runtime: String
    var build: [String:Any] { ["format":format, "version":version, "sha256":sha256] }
    static func newer(_ next:String, than current:String) -> Bool {
        func parsed(_ s:String) -> [Int]? {
            guard s.range(of:#"^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}\z"#,options:.regularExpression) != nil else{return nil}
            return s.split(separator:".").compactMap{Int($0)}
        }
        guard let a=parsed(current),let b=parsed(next) else{return false}
        return a.lexicographicallyPrecedes(b)
    }
}

final class NativeReleases {
    private let market: URL
    private let cache: URL
    private let runtime: String
    private let initial: String
    private var codeHashes: [String:String]=[:]
    init(home:URL, runtime:String, initial:String) {
        self.market=home.appendingPathComponent(".local/share/poly-hub-market/plugins/agent-hub")
        self.cache=home.appendingPathComponent(".codex/plugins/cache/poly-hub-market/agent-hub")
        self.runtime=runtime
        self.initial=initial
    }
    private func file(_ base:URL,_ name:String,limit:Int) -> Data? {
        let url=base.appendingPathComponent("ui/dist").appendingPathComponent(name)
        guard url.path==url.resolvingSymlinksInPath().path,
              let attr=try? FileManager.default.attributesOfItem(atPath:url.path),
              attr[.type] as? FileAttributeType == .typeRegular,
              (attr[.ownerAccountID] as? NSNumber)?.uint32Value==getuid(),
              let mode=(attr[.posixPermissions] as? NSNumber)?.intValue, mode & 0o022 == 0,
              let size=attr[.size] as? NSNumber, size.intValue>0, size.intValue<=limit,
              let data=try? Data(contentsOf:url),data.count==size.intValue else{return nil}
        return data
    }
    private func sha(_ data:Data)->String {
        SHA256.hash(data:data).map{String(format:"%02x",$0)}.joined()
    }
    private func split(_ html:String)->(css:String,js:String)? {
        guard let start=html.range(of:"<style data-poly>"),
              let end=html.range(of:"</style></head>",range:start.upperBound..<html.endIndex),
              let script=html.range(of:"<body><div id=\"app\"></div><script>",range:end.upperBound..<html.endIndex),
              let close=html.range(of:"</script></body></html>",options:.backwards),close.upperBound==html.endIndex,
              script.upperBound<close.lowerBound,start.upperBound<end.lowerBound else{return nil}
        return (String(html[start.upperBound..<end.lowerBound]),String(html[script.upperBound..<close.lowerBound]))
    }
    // Ignore only the two build labels. Changes to interaction code must
    // mount a new module even when its stylesheet is identical.
    private func codeHash(_ js:String,_ version:String)->String {
        let normalized=js.replacingOccurrences(of:"\"\(version)\"",with:"\"__POLY_BUILD__\"")
            .replacingOccurrences(of:"Poly Hub \(version)</small>",with:"Poly Hub __POLY_BUILD__</small>")
        return sha(Data(normalized.utf8))
    }
    func didLoad(_ html:String) {
        if let parts=split(html){codeHashes[initial]=codeHash(parts.js,initial)}
    }
    private func candidate(_ current:String)->NativeManifest? {
        // Publishing the versioned cache by atomic rename is the commit point.
        let name="native-release.json"
        guard current==initial || codeHashes[current] != nil,
              let bytes=file(market,name,limit:2048),
              let info=try? JSONDecoder().decode(NativeManifest.self,from:bytes),
              info.format==1,NativeManifest.newer(info.version,than:current),
              info.runtime==runtime,runtime.count==64,info.sha256.count==64,
              file(cache.appendingPathComponent(info.version),name,limit:2048)==bytes else{return nil}
        return info
    }
    func probe(_ current:String)->[String:Any]? { candidate(current)?.build }
    func stage(_ current:String,_ digest:String,in view:WKWebView,reply:@escaping(Any?,String?)->Void) {
        // No path or JavaScript can be supplied by a web view or a message.
        guard let info=candidate(current),info.sha256==digest,
              let data=file(market,"native.html",limit:4_000_000),
              sha(data)==digest,
              file(cache.appendingPathComponent(info.version),"native.html",limit:4_000_000)==data,
              candidate(current)?.sha256==digest,
              let html=String(data:data,encoding:.utf8),let parts=split(html) else{
            reply(nil,"新版界面还未就绪");return
        }
        let code=codeHash(parts.js,info.version)
        let stylesOnly=codeHashes[current]==code
        codeHashes[info.version]=code
        let answer:[String:Any]=["css":parts.css,"stylesOnly":stylesOnly,"version":info.version]
        if stylesOnly {reply(answer,nil);return}
        // Run only the validated local IIFE in the existing page world. The
        // document keeps its hash-only script CSP and gains no eval capability.
        view.evaluateJavaScript(parts.js+"\n;void 0;"){_,err in
            if err != nil {reply(nil,"新界面初始化失败")} else {reply(answer,nil)}
        }
    }
}
