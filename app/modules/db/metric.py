from datetime import timedelta
from itertools import islice
from typing import Literal

from peewee import fn

import app.modules.roxy_wi_tools as roxy_wi_tools
from app.modules.common.time import utc_now
from app.modules.db.common import out_error
from app.modules.db.db_model import (
	ApacheMetrics,
	Metrics,
	MetricsHttpStatus,
	NginxMetrics,
	Server,
	WafMetrics,
)

MODELS = {
	'haproxy': Metrics,
	'nginx': NginxMetrics,
	'apache': ApacheMetrics,
	'http': MetricsHttpStatus,
	'waf': WafMetrics
}


def insert_service_metrics(service: Literal['haproxy', 'nginx', 'apache', 'waf', 'http'], **kwargs):
	get_date = roxy_wi_tools.GetDate()
	cur_date = get_date.return_date('regular')
	kwargs['date'] = cur_date
	model = MODELS[service]
	try:
		model.insert(**kwargs).execute()
	except Exception as e:
		out_error(e)


def delete_service_metrics(service: Literal['haproxy', 'http', 'waf', 'nginx', 'apache']) -> None:
	from app.modules.db.service_event_storage import prune_history
	model = MODELS[service]
	try:
		prune_history('metrics', 3, models=(model,))
	except Exception as e:
		out_error(e)


def select_metrics(serv, service, **kwargs):
	try:
		# Map service to the appropriate model
		if service in ('nginx', 'apache', 'waf'):
			if service == 'nginx':
				model = NginxMetrics
			elif service == 'apache':
				model = ApacheMetrics
			else:  # waf
				model = WafMetrics
		elif service == 'http_metrics':
			model = MetricsHttpStatus
		else:
			model = Metrics

		time_range = kwargs.get('time_range', '30')
		# Create a base query
		fields = [field for field in model._meta.sorted_fields if field.name not in ('event_id', 'event_key')]
		query = model.select(*fields).where(model.serv == serv)

		# Add time-based filtering
		now = utc_now()
		# A worker clock may be ahead of the controller. Keep future samples
		# stored, but never let them appear as the latest point in this window.
		query = query.where(model.date <= now)

		if time_range == 1:
			# Last 1 minute
			query = query.where(model.date >= now - timedelta(minutes=1))
		elif time_range == 60:
			# Last 60 minutes
			query = query.where(model.date >= now - timedelta(minutes=60))
		elif time_range == 180:
			# Last 180 minutes
			query = query.where(model.date >= now - timedelta(minutes=180))
		elif time_range == 360:
			# Last 360 minutes
			query = query.where(model.date >= now - timedelta(minutes=360))
		elif time_range == 720:
			# Last 720 minutes
			query = query.where(model.date >= now - timedelta(minutes=720))
		else:
			# Default: last 30 minutes
			query = query.where(model.date >= now - timedelta(minutes=30))

		# Order by date
		query = query.order_by(model.date.asc())
		# Use the same ordered row sampling on both database engines. MySQL's
		# DIV is an infix operator, not a SQL function; grouping full rows
		# would also fail under ONLY_FULL_GROUP_BY. Avoid materializing an
		# additional list of unsampled rows.
		step = {60: 2, 180: 5, 360: 7, 720: 9}.get(time_range, 1)
		return list(islice(query.dicts().iterator(), 0, None, step))

	except Exception as e:
		out_error(e)
		return []


def select_servers_metrics_for_master(group_id: int):
	query = Server.select(Server.ip).where(
		((Server.haproxy_metrics == 1) | (Server.nginx_metrics == 1) | (Server.apache_metrics == 1))
		& (Server.group_id == group_id)
	)

	try:
		return query.execute()
	except Exception as e:
		out_error(e)


def select_metrics_enabled(service: Literal['haproxy', 'nginx', 'apache']):
	query_where = {
		'haproxy': ((Server.haproxy_metrics == 1) & (Server.haproxy == 1)),
		'nginx': ((Server.nginx_metrics == 1) & (Server.nginx == 1)),
		'apache': ((Server.apache_metrics == 1) & (Server.apache == 1)),
	}
	try:
		return Server.select(Server.ip).where(query_where[service] & (Server.enabled == 1)).execute()
	except Exception as e:
		out_error(e)



def select_metrics_enabled_with_group(service: Literal['haproxy', 'nginx', 'apache'], group_id: int):
	query_where = {
		'haproxy': ((Server.haproxy_metrics == 1) & (Server.haproxy == 1)),
		'nginx': ((Server.nginx_metrics == 1) & (Server.nginx == 1)),
		'apache': ((Server.apache_metrics == 1) & (Server.apache == 1)),
	}
	try:
		return Server.select(Server.ip, Server.hostname).where(query_where[service] & (Server.enabled == 1) & (Server.group_id == group_id)).execute()
	except Exception as e:
		out_error(e)


def select_chart_samples(service, addresses, since, until):
	"""Stream only chart columns, in series order, in one query per metric type."""
	model = MODELS[service]
	if service == 'haproxy':
		fields = (model.curr_con, model.cur_ssl_con, model.sess_rate)
	elif service == 'http':
		fields = (model.ok_ans, model.redir_ans, model.not_found_ans, model.err_ans)
	else:
		fields = (model.conn,)
	return (model.select(model.serv, model.date, *fields)
			.where(model.serv.in_(addresses), model.date.between(since, until))
			.order_by(model.serv, model.date).tuples().iterator())


def select_table_metrics(group_id):
	"""Return HAProxy session rates and connection counts for each reporting window."""
	try:
		now = utc_now()
		windows = (
			('1h', now - timedelta(hours=1)),
			('24h', now - timedelta(hours=24)),
			('3d', now - timedelta(days=3)),
		)

		# Get servers with haproxy metrics enabled
		server_query = Server.select(Server.ip, Server.hostname).where(
			(Server.haproxy_metrics == 1) &
			(Server.enabled == 1) &
			(Server.group_id == group_id)
		)

		# Get list of server IPs
		servers = list(server_query.execute())
		if not servers:
			return []

		server_ips = [server.ip for server in servers]

		# Create a dictionary to store results
		results = {}
		for server in servers:
			results[server.ip] = {
				'ip': server.ip,
				'hostname': server.hostname,
				'avg_sess_1h': 0,
				'avg_sess_24h': 0,
				'avg_sess_3d': 0,
				'max_sess_1h': 0,
				'max_sess_24h': 0,
				'max_sess_3d': 0,
				'avg_cur_1h': 0,
				'avg_cur_24h': 0,
				'avg_cur_3d': 0,
				'max_con_1h': 0,
				'max_con_24h': 0,
				'max_con_3d': 0
			}

		# Use CurrConns for both aggregates. CurrSslConns tracks TLS endpoints on both sides.
		for period, since in windows:
			metrics = (Metrics
				.select(
					Metrics.serv,
					fn.ROUND(fn.AVG(Metrics.sess_rate), 1).alias('avg_sess'),
					fn.MAX(Metrics.sess_rate).alias('max_sess'),
					fn.ROUND(fn.AVG(Metrics.curr_con), 1).alias('avg_cur'),
					fn.MAX(Metrics.curr_con).alias('max_con'),
				)
				.where(Metrics.serv.in_(server_ips), Metrics.date.between(since, now))
				.group_by(Metrics.serv)
			)

			for metric in metrics:
				row = results.get(metric.serv)
				if row is None:
					continue
				row[f'avg_sess_{period}'] = metric.avg_sess or 0
				row[f'max_sess_{period}'] = metric.max_sess or 0
				row[f'avg_cur_{period}'] = metric.avg_cur or 0
				row[f'max_con_{period}'] = metric.max_con or 0

		# Convert dictionary to list of dictionaries
		return list(results.values())

	except Exception as e:
		out_error(e)
		return []


def select_service_table_metrics(service: str, group_id: int):
	try:
		# Map service to the appropriate model
		if service == 'nginx':
			model = NginxMetrics
			metrics_field = Server.nginx_metrics
		elif service == 'apache':
			model = ApacheMetrics
			metrics_field = Server.apache_metrics
		else:
			return []  # Unsupported service

		# Get current time
		now = utc_now()

		# Define time ranges
		one_hour_ago = now - timedelta(hours=1)
		one_day_ago = now - timedelta(hours=24)
		three_days_ago = now - timedelta(days=3)

		# Scope aggregate metrics to the user's active group, including group 1.
		server_query = Server.select(Server.ip, Server.hostname).where(
			(metrics_field == 1) &
			(Server.enabled == 1) &
			(Server.group_id == group_id)
		)

		# Get list of server IPs
		servers = list(server_query.execute())
		if not servers:
			return []

		server_ips = [server.ip for server in servers]

		# Create a dictionary to store results
		results = {}
		for server in servers:
			results[server.ip] = {
				'ip': server.ip,
				'hostname': server.hostname,
				'avg_cur_1h': 0,
				'avg_cur_24h': 0,
				'avg_cur_3d': 0,
				'max_con_1h': 0,
				'max_con_24h': 0,
				'max_con_3d': 0
			}

		# Calculate metrics for each time range
		# 1 hour metrics
		one_hour_metrics = (model
			.select(
				model.serv,
				fn.ROUND(fn.AVG(model.conn), 1).alias('avg_cur'),
				fn.MAX(model.conn).alias('max_con')
			)
			.where(
				(model.serv.in_(server_ips)) &
				(model.date >= one_hour_ago) &
				(model.date <= now)
			)
			.group_by(model.serv)
		)

		for metric in one_hour_metrics:
			if metric.serv in results:
				results[metric.serv]['avg_cur_1h'] = metric.avg_cur or 0
				results[metric.serv]['max_con_1h'] = metric.max_con or 0

		# 24 hour metrics
		day_metrics = (model
			.select(
				model.serv,
				fn.ROUND(fn.AVG(model.conn), 1).alias('avg_cur'),
				fn.MAX(model.conn).alias('max_con')
			)
			.where(
				(model.serv.in_(server_ips)) &
				(model.date >= one_day_ago) &
				(model.date <= now)
			)
			.group_by(model.serv)
		)

		for metric in day_metrics:
			if metric.serv in results:
				results[metric.serv]['avg_cur_24h'] = metric.avg_cur or 0
				results[metric.serv]['max_con_24h'] = metric.max_con or 0

		# 3 day metrics
		three_day_metrics = (model
			.select(
				model.serv,
				fn.ROUND(fn.AVG(model.conn), 1).alias('avg_cur'),
				fn.MAX(model.conn).alias('max_con')
			)
			.where(
				(model.serv.in_(server_ips)) &
				(model.date >= three_days_ago) &
				(model.date <= now)
			)
			.group_by(model.serv)
		)

		for metric in three_day_metrics:
			if metric.serv in results:
				results[metric.serv]['avg_cur_3d'] = metric.avg_cur or 0
				results[metric.serv]['max_con_3d'] = metric.max_con or 0

		# Convert dictionary to list of dictionaries
		return list(results.values())

	except Exception as e:
		out_error(e)
		return []
