// One local page at a time. Render pixels only, without following PDF links.
import Foundation
import PDFKit
import AppKit

let input = FileHandle.standardInput.readDataToEndOfFile()
guard let doc = PDFDocument(data: input), !doc.isLocked,
      let number = Int(CommandLine.arguments.last ?? ""), number > 0,
      let page = doc.page(at: number - 1) else { exit(1) }
let image = page.thumbnail(of: NSSize(width: 1320, height: 1700), for: .cropBox)
guard let tiff = image.tiffRepresentation,
      let bitmap = NSBitmapImageRep(data: tiff),
      let jpg = bitmap.representation(using: .jpeg, properties: [.compressionFactor: 0.86])
else { exit(1) }
let result: [String: Any] = ["kind":"image", "mime":"image/jpeg", "page":number,
                             "pages":doc.pageCount, "data":jpg.base64EncodedString()]
FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: result))
