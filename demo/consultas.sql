-- Consultas de ejemplo: cópialas en harlequin y ejecútalas con Ctrl+Enter
select * from clientes;
select * from productos order by precio desc;
select * from ventas_detalle order by fecha desc limit 100;
select * from ventas_por_mes;
select * from top_productos limit 10;
select ciudad, count(*) pedidos, round(sum(total),2) ingresos from ventas_detalle group by ciudad order by ingresos desc;
