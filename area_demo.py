def area(width, height):
    return width * height


if __name__ == "__main__":
    assert area(3, 5) == 15, "3 × 5 的面积应该是 15"
    assert area(0, 5) == 0, "宽为 0 时面积应该是 0"
    print("测试通过")