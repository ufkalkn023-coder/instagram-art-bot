// Face rectangles in an image with Apple Vision (macOS), printed as JSON in pixel
// coordinates with a top-left origin: [{"x":..,"y":..,"w":..,"h":..,"confidence":..}].
// Used by src/cover_lab/face_guard.py; no network, no model download.
import Foundation
import Vision
import ImageIO

guard CommandLine.arguments.count == 2 else {
    FileHandle.standardError.write("usage: face_detect <image>\n".data(using: .utf8)!)
    exit(2)
}
let url = URL(fileURLWithPath: CommandLine.arguments[1])
guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
      let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
    FileHandle.standardError.write("cannot read image\n".data(using: .utf8)!)
    exit(3)
}
let width = Double(image.width), height = Double(image.height)
let request = VNDetectFaceRectanglesRequest()
let handler = VNImageRequestHandler(cgImage: image, options: [:])
do {
    try handler.perform([request])
} catch {
    FileHandle.standardError.write("vision failed: \(error)\n".data(using: .utf8)!)
    exit(4)
}
var faces: [[String: Double]] = []
for face in request.results ?? [] {
    let box = face.boundingBox  // normalized, bottom-left origin
    faces.append([
        "x": box.minX * width,
        "y": (1.0 - box.maxY) * height,
        "w": box.width * width,
        "h": box.height * height,
        "confidence": Double(face.confidence),
    ])
}
let data = try! JSONSerialization.data(withJSONObject: faces, options: [])
print(String(data: data, encoding: .utf8)!)
