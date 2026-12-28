import AppKit
import WebKit

// A single use stdio transport. A new service always gets new pipes. In-flight
// replies and exit callbacks are scoped to their original process.
final class Link {
    let service=Process(), input=Pipe(), output=Pipe()
    var ready=false
    func stop(){
        try? input.fileHandleForWriting.close()
        if service.isRunning {service.terminate()}
    }
}

final class Window: NSObject, NSApplicationDelegate, WKScriptMessageHandlerWithReply, WKNavigationDelegate, WKUIDelegate {
    typealias Reply=(Any?,String?)->Void
    var win: NSWindow!
    var view: WKWebView!
    var link: Link?
    let serial = DispatchQueue(label: "PolyHub.write")
    var serialId=0
    var pending:[Int:Reply]=[:]
    var writes=Set<Int>()
    // The desktop distribution embeds a private service. The Codex plugin
    // edition continues to use the service next to the application.
    let root:URL = {
        if let local=Bundle.main.resourceURL?.appendingPathComponent("runtime"),
           FileManager.default.isExecutableFile(atPath:local.appendingPathComponent("bin/agent-hub").path){
            return local
        }
        return Bundle.main.bundleURL.deletingLastPathComponent()
    }()
    let releases=NativeReleases(home:FileManager.default.homeDirectoryForCurrentUser.resolvingSymlinksInPath(),
        runtime:Bundle.main.object(forInfoDictionaryKey:"PolyRuntime") as? String ?? "",
        initial:Bundle.main.object(forInfoDictionaryKey:"CFBundleShortVersionString") as? String ?? "")
    var closed=false, uiLoaded=false, uncertain=false, retrying=false
    var attempt=0, ticket=0, sequence=0
    let delays:[Double]=[0.5,2,6]
    let readOnly:Set<String>=["app_get_dashboard","app_poly_detail","app_get_session_detail","app_task_detail","app_workflow_template","app_task_records","app_job_status",
        "app_handoff_context","app_list_models","app_list_skills","app_pick_folders"]
    static func launch(_ args:[String])->[String:String] {
        var result=[String:String]()
        for arg in args where arg.hasPrefix("--hub-"){
            let parts=arg.dropFirst(6).split(separator:"=",maxSplits:1)
            guard parts.count==2 else{continue}
            let key=String(parts[0]), value=String(parts[1])
            switch key {
            case "tab" where ["sessions","tasks","records","workflow","handoff"].contains(value),
                 "engine" where ["all","codex","agy","kimi","deepseek"].contains(value):
                result[key]=value
            case "project_id" where value.range(of:#"^[\p{L}\p{N}_.:-]{1,160}\z"#,options:.regularExpression) != nil:
                result[key]=value
            default:break
            }
        }
        return result
    }
    func applicationDidFinishLaunching(_ n: Notification) {
        let menu = NSMenu()
        let file=menu.addItem(withTitle:"Poly Hub",action:nil,keyEquivalent:"")
        file.submenu=NSMenu()
        file.submenu?.addItem(withTitle:"关闭窗口",action:#selector(NSWindow.performClose(_:)),keyEquivalent:"w")
        file.submenu?.addItem(withTitle:"退出 Poly Hub",action:#selector(NSApplication.terminate(_:)),keyEquivalent:"q")
        let edit=menu.addItem(withTitle:"编辑",action:nil,keyEquivalent:"")
        edit.submenu=NSMenu(title:"编辑")
        for (title,action,key) in [("撤销","undo:","z"),("剪切","cut:","x"),("复制","copy:","c"),("粘贴","paste:","v"),("全选","selectAll:","a")] {
            edit.submenu?.addItem(withTitle:title,action:Selector(action),keyEquivalent:key)
        }
        NSApp.mainMenu=menu
        let conf=WKWebViewConfiguration()
        conf.websiteDataStore = .nonPersistent()
        conf.userContentController.addScriptMessageHandler(self, contentWorld:.page, name:"hub")
        view=WKWebView(frame:.zero,configuration:conf)
        view.navigationDelegate=self
        // WKWebView does not present an NSOpenPanel for <input type="file">
        // unless its UI delegate implements the open-panel callback. Without
        // this, the attachment button appears to do nothing in the standalone
        // macOS window even though it works in the browser preview.
        view.uiDelegate=self
        win=NSWindow(contentRect:NSRect(x:0,y:0,width:1180,height:790),styleMask:[.titled,.closable,.miniaturizable,.resizable],backing:.buffered,defer:false)
        win.title="Poly Hub"
        win.minSize=NSSize(width:380,height:520)
        win.setFrameAutosaveName("PolyHubWindow")
        win.contentView=view
        win.center()
        win.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps:true)
        show("正在连接 Poly Hub…")
        startService()
    }
    func show(_ text:String){
        view.loadHTMLString("<meta charset='utf-8'><body style='background:#f7f8fc;color:#37374b;font:16px -apple-system;text-align:center;margin-top:25vh'>"+text+"</body>",baseURL:nil)
    }
    func status()->[String:Any]{
        ["sequence":sequence,"online":link?.ready==true,"retrying":retrying,"uncertain":uncertain]
    }
    func publish(){
        sequence+=1
        guard uiLoaded,!closed else{return}
        view.callAsyncJavaScript("window.dispatchEvent(new CustomEvent('polyhub-link',{detail:info}))",
            arguments:["info":status()],in:nil,in:.page,completionHandler:nil)
    }
    func loadPage(){
        guard !uiLoaded, !closed else{return}
        guard let html=try? String(contentsOf:root.appendingPathComponent("ui/dist/native.html"),encoding:.utf8)
        else {show("找不到本机界面文件，请检查插件安装。");return}
        releases.didLoad(html)
        uiLoaded=true
        view.loadHTMLString(html,baseURL:nil)
    }
    func startService(){
        guard !closed,link==nil else{return}
        ticket+=1
        retrying=true
        let channel=Link()
        link=channel
        publish()
        let service=channel.service
        service.executableURL=root.appendingPathComponent("bin/agent-hub")
        service.currentDirectoryURL=root
        service.standardInput=channel.input
        service.standardOutput=channel.output
        service.standardError=FileHandle.nullDevice
        service.terminationHandler={ [weak self,weak channel] _ in
            DispatchQueue.main.async { [weak self,weak channel] in
                if let channel=channel{self?.fail(channel)}
            }
        }
        do {
            try service.run()
            DispatchQueue.global().async { [weak self] in self?.listen(channel) }
            call("initialize", ["protocolVersion":"2025-06-18","capabilities":[String:Any](),
                "clientInfo":["name":"poly-hub-window","version":"1"]]) { [weak self,weak channel] result,err in
                guard let s=self,let channel=channel,s.link===channel else{return}
                guard err==nil,result != nil else{s.fail(channel);return}
                s.write(["jsonrpc":"2.0","method":"notifications/initialized"],channel)
                channel.ready=true
                s.retrying=false
                s.publish()
                s.loadPage()
                // A crash loop immediately after initialization must also be bounded.
                DispatchQueue.main.asyncAfter(deadline:.now()+30){ [weak self,weak channel] in
                    if let channel=channel,self?.link===channel{self?.attempt=0}
                }
            }
        }catch{fail(channel)}
    }
    func fail(_ channel:Link){
        guard !closed,link===channel else{return}
        link=nil
        channel.stop()
        let active=pending
        pending.removeAll()
        if !writes.isEmpty {uncertain=true}
        let mutations=writes
        writes.removeAll()
        retrying=attempt<delays.count
        publish()
        loadPage()
        for (id,reply) in active{
            reply(nil,mutations.contains(id) ? "操作结果待确认，请先核对执行记录" : "本机服务连接中断")
        }
        guard retrying else{return}
        let wait=delays[attempt], currentTicket=ticket
        attempt+=1
        DispatchQueue.main.asyncAfter(deadline:.now()+wait){[weak self] in
            guard let s=self,s.ticket==currentTicket else{return}
            s.startService()
        }
    }
    func listen(_ channel:Link){
        let handle=channel.output.fileHandleForReading
        var buf=Data()
        while true {
            let chunk=handle.availableData
            if chunk.isEmpty || buf.count+chunk.count>32*1024*1024 {
                DispatchQueue.main.async{self.fail(channel)}
                return
            }
            buf.append(chunk)
            while let index=buf.firstIndex(of:10){
                let line=buf[buf.startIndex..<index]
                buf.removeSubrange(buf.startIndex...index)
                if let msg=try? JSONSerialization.jsonObject(with:line) as? [String:Any],
                   let id=msg["id"] as? Int {
                    DispatchQueue.main.async {
                        guard self.link===channel else{return}
                        self.writes.remove(id)
                        self.pending.removeValue(forKey:id)?(msg["result"],msg["error"]==nil ? nil : "本机插件未能执行此操作")
                    }
                }
            }
        }
    }
    func write(_ body:[String:Any],_ channel:Link){
        guard JSONSerialization.isValidJSONObject(body),let data=try? JSONSerialization.data(withJSONObject:body)
        else {fail(channel);return}
        serial.async{[weak self] in
            do{try channel.input.fileHandleForWriting.write(contentsOf:data+Data([10]))}
            catch{DispatchQueue.main.async{[weak self] in self?.fail(channel)}}
        }
    }
    func call(_ method:String,_ params:[String:Any], completion:@escaping Reply){
        guard let channel=link, channel.ready || method=="initialize" else{
            completion(nil,"本机服务未连接，此操作未提交");return
        }
        serialId+=1
        let id=serialId
        pending[id]=completion
        if method=="tools/call",let name=params["name"] as? String,!readOnly.contains(name) {
            let target=(params["arguments"] as? [String:Any])?["target"] as? String ?? ""
            let preview=name=="app_open_reference" && (target.hasPrefix("poly-hub:preview/") || target.hasPrefix("poly-hub:resolve/"))
            let setupRead=name=="app_first_run" && ["detect","preview"].contains((params["arguments"] as? [String:Any])?["action"] as? String ?? "")
            if !preview && !setupRead {writes.insert(id)}
        }
        write(["id":id,"jsonrpc":"2.0","method":method,"params":params],channel)
        DispatchQueue.main.asyncAfter(deadline:.now()+(method=="initialize" ? 12:65)){[weak self] in
            guard let s=self,let reply=s.pending.removeValue(forKey:id) else{return}
            if s.writes.remove(id) != nil{s.uncertain=true;s.publish()}
            reply(nil,"等待超时，请先刷新确认进度。")
        }
    }
    func userContentController(_ c: WKUserContentController,didReceive message:WKScriptMessage,replyHandler:@escaping Reply){
        guard message.frameInfo.isMainFrame, message.webView===view,
            let request=message.body as? [String:Any],let name=request["name"] as? String,
            let args=request["arguments"] as? [String:Any] else {replyHandler(nil,"无效的调用");return}
        switch name{
        case "native_probe":
            guard let current=args["current"] as? String else{replyHandler(nil,"缺少界面版本");return}
            if !writes.isEmpty || uncertain || link?.ready != true {replyHandler(NSNull(),nil);return}
            if let build=releases.probe(current) {replyHandler(build,nil)}
            else {replyHandler(NSNull(),nil)}
        case "native_stage":
            guard writes.isEmpty,!uncertain,link?.ready==true,let current=args["current"] as? String,
                  let digest=args["sha256"] as? String else{replyHandler(nil,"请稍后再试");return}
            releases.stage(current,digest,in:view,reply:replyHandler)
        case "native_start":
            var info=status()
            info["launch"]=Self.launch(CommandLine.arguments)
            replyHandler(info,nil)
        case "native_retry":
            if link==nil && !retrying{attempt=0;startService()}
            replyHandler(status(),nil)
        case "native_ack":
            uncertain=false
            publish()
            replyHandler(status(),nil)
        default:
            guard name.hasPrefix("app_") else{replyHandler(nil,"无效的调用");return}
            call("tools/call",["name":name,"arguments":args],completion:replyHandler)
        }
    }
    func webView(_ webView:WKWebView,decidePolicyFor action:WKNavigationAction,decisionHandler:@escaping(WKNavigationActionPolicy)->Void){
        // The only child document is a sandboxed static HTML preview.
        let url=action.request.url?.absoluteString
        let embedded=action.targetFrame?.isMainFrame == false && url=="about:srcdoc"
        decisionHandler((url=="about:blank" || embedded) && action.navigationType == .other ? .allow : .cancel)
    }
    func webView(_ webView: WKWebView,
                 runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = true
        panel.resolvesAliases = true
        panel.beginSheetModal(for: win) { response in
            completionHandler(response == .OK ? panel.urls : nil)
        }
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender:NSApplication)->Bool{return true}
    func applicationWillTerminate(_ n:Notification){
        closed=true
        ticket+=1
        let channel=link
        link=nil
        channel?.stop()
    }
}
signal(SIGPIPE,SIG_IGN)
let app=NSApplication.shared
let delegate=Window()
app.setActivationPolicy(.regular)
app.delegate=delegate
app.run()
