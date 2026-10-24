import pytesseract  # needed for OCR
from PIL import Image  # needed for image processing

while True:
    imagePath = input("Enter the path to the image file (or 'exit' to quit): ")
    if imagePath.lower() == 'exit':
        break

    try:
        # Open the image using PIL
        image = Image.open(imagePath)

        # Perform OCR using pytesseract
        text = pytesseract.image_to_string(image)

        print("Extracted Text:")
        print(text)
        print("\nPress Enter to continue or type 'exit' to quit.\n")
    except Exception as e:  # noqa: BLE001 - a test script: report and go on
        print(f"An error occurred: {e}")