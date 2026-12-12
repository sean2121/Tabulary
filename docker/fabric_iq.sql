-- Tables for the ontology tutorial data of microsoft/fabric-samples (docs-samples/iq/ontology/new-experience, MIT).
-- Column order follows the CSV files, which load_demo.sh downloads. No foreign keys, and fact_inventory_positions has
-- no primary key: the files declare neither.
CREATE TABLE dim_refrigeration_units (
    unit_id text NOT NULL,
    store_id text,
    model text,
    zone text,
    minimum_safe_temp_c numeric,
    maximum_safe_temp_c numeric,
    commissioned_date date,
    active boolean
);
CREATE TABLE dimlocations (
    location_id text NOT NULL,
    location_type text,
    name text,
    region text,
    city text,
    state_province text,
    country text,
    priority_tier text,
    operating_status text,
    selling_area_sq_ft integer,
    storage_capacity_pallets integer,
    latitude numeric,
    longitude numeric
);
CREATE TABLE dimproducts (
    product_id text NOT NULL,
    product_name text,
    brand text,
    category text,
    subcategory text,
    storage_class text,
    minimum_storage_temp_c numeric,
    maximum_storage_temp_c numeric,
    shelf_life_days integer,
    sell_by_date_required boolean,
    supplier_id text,
    standard_unit_price numeric,
    standard_unit_cost numeric
);
CREATE TABLE dimsuppliers (
    supplier_id text NOT NULL,
    supplier_name text,
    country text,
    service_level_target_pct numeric,
    primary_contact_role text,
    active boolean
);
CREATE TABLE fact_inventory_positions (
    store_id text,
    product_id text,
    snapshot_date_time timestamp with time zone,
    on_hand_quantity integer,
    safety_stock_quantity integer,
    reorder_point_quantity integer,
    inbound_quantity integer,
    shelf_available_units integer,
    shelf_capacity_units integer,
    next_delivery_date_time timestamp with time zone,
    inventory_status integer
);
CREATE TABLE factsales (
    sale_id text NOT NULL,
    store_id text,
    product_id text,
    sale_timestamp timestamp without time zone,
    units integer,
    net_sales_amount numeric,
    cost_amount numeric,
    discount_amount numeric,
    channel text
);
CREATE TABLE factshipments (
    shipment_id text NOT NULL,
    from_location_id text,
    to_store_id text,
    product_id text,
    quantity integer,
    scheduled_arrival timestamp with time zone,
    estimated_arrival timestamp with time zone,
    status text,
    carrier text,
    temperature_controlled boolean
);
CREATE TABLE refrigeration_telemetry (
    telemetry_id text NOT NULL,
    unit_id text,
    "timestamp" timestamp with time zone,
    temperature_c numeric,
    humidity_pct numeric,
    door_open boolean,
    sensor_status text
);
ALTER TABLE dim_refrigeration_units
    ADD CONSTRAINT dim_refrigeration_units_pkey PRIMARY KEY (unit_id);
ALTER TABLE dimlocations
    ADD CONSTRAINT dimlocations_pkey PRIMARY KEY (location_id);
ALTER TABLE dimproducts
    ADD CONSTRAINT dimproducts_pkey PRIMARY KEY (product_id);
ALTER TABLE dimsuppliers
    ADD CONSTRAINT dimsuppliers_pkey PRIMARY KEY (supplier_id);
ALTER TABLE factsales
    ADD CONSTRAINT factsales_pkey PRIMARY KEY (sale_id);
ALTER TABLE factshipments
    ADD CONSTRAINT factshipments_pkey PRIMARY KEY (shipment_id);
ALTER TABLE refrigeration_telemetry
    ADD CONSTRAINT refrigeration_telemetry_pkey PRIMARY KEY (telemetry_id);
