-- Run once as the owner of a dedicated, empty demo database.
CREATE TABLE stores (
    id INT PRIMARY KEY,
    name VARCHAR(40) NOT NULL
);
CREATE TABLE vendors (
    id INT PRIMARY KEY,
    name VARCHAR(40) NOT NULL
);
CREATE TABLE monthly_sales (
    store_id INT NOT NULL,
    vendor_id INT NOT NULL,
    sales_month CHAR(7) NOT NULL,
    units INT NOT NULL,
    revenue DECIMAL(10,2) NOT NULL,
    PRIMARY KEY (store_id, vendor_id, sales_month),
    FOREIGN KEY (store_id) REFERENCES stores(id),
    FOREIGN KEY (vendor_id) REFERENCES vendors(id)
);
INSERT INTO stores VALUES (1, 'North'), (2, 'South');
INSERT INTO vendors VALUES (1, 'Aster'), (2, 'Birch');
INSERT INTO monthly_sales VALUES
    (1, 1, '2025-01', 40, 400), (1, 2, '2025-01', 10, 100),
    (2, 1, '2025-01', 20, 200), (2, 2, '2025-01', 30, 300),
    (1, 1, '2025-02', 20, 200), (1, 2, '2025-02', 10, 100),
    (2, 1, '2025-02', 20, 200), (2, 2, '2025-02', 35, 350);

INSERT INTO vendors VALUES
    (3,'Cedar'), (4,'Dahlia'), (5,'Elm'), (6,'Fir'), (7,'Grove'),
    (8,'Hazel'), (9,'Iris'), (10,'Juniper'), (11,'Kale');
INSERT INTO monthly_sales VALUES
    (1,3,'2024-12',1,90), (1,4,'2024-12',1,80), (1,5,'2024-12',1,70),
    (1,6,'2024-12',1,60), (1,7,'2024-12',1,50), (1,8,'2024-12',1,40),
    (1,9,'2024-12',1,30), (1,10,'2024-12',1,20), (1,11,'2024-12',1,10);

-- Two markets have identical totals and different underlying drivers.
CREATE TABLE product_sales (
    market VARCHAR(20) NOT NULL,
    sales_month CHAR(7) NOT NULL,
    product VARCHAR(20) NOT NULL,
    units INT NOT NULL,
    revenue DECIMAL(10,2) NOT NULL,
    PRIMARY KEY (market, sales_month, product)
);
INSERT INTO product_sales VALUES
    ('East','2025-01','Basic',50,250), ('East','2025-01','Premium',50,750),
    ('East','2025-02','Basic',50,212.50), ('East','2025-02','Premium',50,637.50),
    ('West','2025-01','Basic',50,250), ('West','2025-01','Premium',50,750),
    ('West','2025-02','Basic',65,325), ('West','2025-02','Premium',35,525);
CREATE TABLE market_totals (
    market VARCHAR(20) NOT NULL,
    sales_month CHAR(7) NOT NULL,
    units INT NOT NULL,
    revenue DECIMAL(10,2) NOT NULL,
    PRIMARY KEY (market, sales_month)
);
INSERT INTO market_totals
    SELECT market, sales_month, SUM(units), SUM(revenue)
    FROM product_sales GROUP BY market, sales_month;
