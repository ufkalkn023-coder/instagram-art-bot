// Apple Vision image classification for one image, printed as JSON:
// {"labels": [{"id": "painting", "confidence": 0.93}, ...], "faces": N}
// Labels with confidence >= 0.05, most confident first. Used by src/image_record_match.py;
// no network, no model download.
import Foundation
import Vision
import ImageIO

guard CommandLine.arguments.count == 2 else {
    FileHandle.standardError.write("usage: classify_image <image>\n".data(using: .utf8)!)
    exit(2)
}
let url = URL(fileURLWithPath: CommandLine.arguments[1])
guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
      let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
    FileHandle.standardError.write("cannot read image\n".data(using: .utf8)!)
    exit(3)
}
let classify = VNClassifyImageRequest()
let faces = VNDetectFaceRectanglesRequest()
let handler = VNImageRequestHandler(cgImage: image, options: [:])
do {
    try handler.perform([classify, faces])
} catch {
    FileHandle.standardError.write("vision failed: \(error)\n".data(using: .utf8)!)
    exit(4)
}
var labels: [[String: Any]] = []
for observation in classify.results ?? [] where observation.confidence >= 0.05 {
    labels.append(["id": observation.identifier, "confidence": Double(observation.confidence)])
}
labels.sort { ($0["confidence"] as! Double) > ($1["confidence"] as! Double) }
let faceCount = (faces.results ?? []).filter { $0.confidence >= 0.5 }.count
let data = try! JSONSerialization.data(withJSONObject: ["labels": labels, "faces": faceCount], options: [])
print(String(data: data, encoding: .utf8)!)
