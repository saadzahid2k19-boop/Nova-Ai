"""Readable display names for the demo.

Dingdong only publishes numbers for products and categories, so the app gives each
category a made-up type (vegetables, fruit, ...) and each product a made-up name plus
its real number, e.g. "Tomatoes #38". The sales behind every name are real.
"""
FAMILIES = {
    "Vegetables": ["Tomatoes", "Pak choy", "Cucumbers", "Spinach", "Carrots", "Potatoes", "Onions",
                   "Lettuce", "Broccoli", "Eggplant", "Green beans", "Chinese cabbage", "Bean sprouts",
                   "Mushrooms", "Spring onions", "Peppers", "Garlic", "Ginger"],
    "Fruit": ["Bananas", "Apples", "Watermelon", "Grapes", "Oranges", "Mangoes", "Strawberries",
              "Lychees", "Peaches", "Pears", "Cherries", "Kiwis", "Pineapple", "Melon"],
    "Meat": ["Pork belly", "Minced pork", "Pork ribs", "Beef slices", "Minced beef", "Lamb slices",
             "Pork chops", "Beef brisket"],
    "Poultry & eggs": ["Chicken thighs", "Chicken breast", "Chicken wings", "Whole chicken", "Eggs (10)",
                       "Duck", "Quail eggs", "Eggs (30)"],
    "Seafood": ["Prawns", "Tilapia", "Salmon", "Clams", "Squid", "Crab", "Sea bass", "Mussels"],
    "Tofu & soy": ["Firm tofu", "Silken tofu", "Tofu puffs", "Soy milk", "Dried tofu", "Bean curd sheets"],
    "Dairy": ["Fresh milk", "Yoghurt", "Drinking yoghurt", "Cheese slices", "Butter", "Cream"],
    "Bakery": ["White bread", "Steamed buns", "Dumpling wrappers", "Fresh noodles", "Croissants",
               "Rice cakes"],
}
SHELF_LIFE = {"Vegetables": 3, "Fruit": 4, "Meat": 2, "Poultry & eggs": 3, "Seafood": 1,
              "Tofu & soy": 2, "Dairy": 7, "Bakery": 2}
# The biggest-selling categories get the most common types, so the demo reads like a real shop
ORDER = ["Vegetables", "Fruit", "Meat", "Tofu & soy", "Poultry & eggs", "Bakery", "Dairy", "Seafood"]


def families_by_size(sales_by_category):
    """{first_category_id: type}, given total sales per category."""
    ranked = sales_by_category.sort_values(ascending=False).index
    return {int(cat): ORDER[i % len(ORDER)] for i, cat in enumerate(ranked)}


def name_for(product_id, family):
    names = FAMILIES[family]
    return f"{names[int(product_id) % len(names)]} #{int(product_id)}"
