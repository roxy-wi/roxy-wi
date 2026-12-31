function return_service_chart_config() {
    let config = {
        type: 'line',
        data: {
            labels: [],
            datasets: [
                {
                    normalized: true,
                    label: 'Connections',
                    data: [],
                    borderColor: 'rgba(75, 192, 192, 1)',
                    backgroundColor: 'rgba(75, 192, 192, 0.2)',
                    fill: true
                }
            ]
        },
        options: {
            animation: false,
            maintainAspectRatio: false,
            plugins: {
                title: {
                    display: true,
                    text: '',
                    font: {
                        size: 20
                    },
                     legend: {
                         position: 'bottom'
                     }
                },
                legend: {
                    display: true,
                    labels: {
                        color: 'rgb(255, 99, 132)',
                        font: {
                            size: '10',
                            family: 'BlinkMacSystemFont'
                        }
                    },
                    position: 'bottom'
                }
            },
            scales: {
                y: {
                    beginAtZero: true
                },
                x: {
                    ticks: {
                        major: {
                            enabled: true,
                            fontStyle: 'bold'
                        },
                        source: 'data',
                        autoSkip: true,
                        autoSkipPadding: 45,
                        maxRotation: 0
                    }
                }
            }
        }
    }
    return config;
}
// The group dashboard shares a finite request across all charts. A stream per
// canvas would occupy every synchronous web thread even between samples.
function createMetricsDashboard(service) {
    const active = new Map();
    const colors = ['75,192,192', '54,162,235', '255,206,86', '255,86,86'];
    let timer;
    let pending;
    let dirty = false;
    let suspended = false;

    function draw(id, title, labels, points) {
        const canvas = document.getElementById(id);
        if (!canvas) return;
        let chart = active.get(id);
        if (!chart) {
            const config = return_service_chart_config();
            config.options.plugins.title.text = title;
            config.data.datasets = labels.map((label, index) => ({
                label, data: [], fill: true,
                borderColor: `rgb(${colors[index]})`,
                backgroundColor: `rgba(${colors[index]},0.2)`
            }));
            chart = new Chart(canvas, config);
            active.set(id, chart);
        }
        chart.options.plugins.title.text = title;
        chart.data.labels = points.map(row => row[0]);
        chart.data.datasets.forEach((dataset, index) => {
            dataset.data = points.map(row => row[index + 1]);
        });
        chart.update('none');
    }

    function render(snapshot) {
        const current = new Set();
        for (const [ip, data] of Object.entries(snapshot)) {
            const title = `${data.hostname} (${ip})`;
            const id = service === 'haproxy' ? ip : `${service}_${ip}`;
            const labels = service === 'haproxy' ? ['Connections', 'SSL Connections', 'Session rate'] : ['Connections'];
            draw(id, title, labels, data.main);
            current.add(id);
            if (data.http) {
                draw('http_' + ip, 'HTTP statuses for ' + title, ['2xx', '3xx', '4xx', '5xx'], data.http);
                current.add('http_' + ip);
            }
        }
        for (const [id, chart] of active) {
            if (!current.has(id)) {
                chart.destroy();
                active.delete(id);
            }
        }
    }

    function refresh() {
        clearTimeout(timer);
        if (suspended || document.hidden) return;
        // Coalesce range and visibility changes while the last request finishes.
        if (pending) {
            dirty = true;
            return;
        }
        dirty = false;
        pending = $.ajax({
            url: `/metrics/${service}/charts/snapshot`,
            type: 'POST', dataType: 'json', timeout: 30000,
            data: {
                time_range: $('#time-range').val(),
                http: service === 'haproxy' && !$('#hide_http_metrics').is(':checked') ? 1 : 0
            }
        });
        pending.done(snapshot => {
            if (!dirty && !suspended && !document.hidden) render(snapshot);
        }).always(() => {
            pending = null;
            if (!suspended && !document.hidden) timer = setTimeout(refresh, dirty ? 0 : 60000);
        });
    }

    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('pagehide', () => {
        suspended = true;
        clearTimeout(timer);
        if (pending) pending.abort();
    });
    window.addEventListener('pageshow', event => {
        suspended = false;
        if (event.persisted) refresh();
    });
    return refresh;
}

function stream_chart(chart_id, service, service_ip, is_http=0) {
    let random_sleep = getRandomArbitrary(500, 2000);
    sleep(random_sleep);
    const source = new EventSource(`/metrics/${service}/${service_ip}/${is_http}/chart-stream`);
    chart_id.metricStream = source;
    source.onmessage = function (event) {
        const data = JSON.parse(event.data);
        if (chart_id.data.labels.length >= 30) {
            chart_id.data.labels.shift();
            chart_id.data.datasets[0].data.shift();
        }
        chart_id.data.labels.push(data.time);
        chart_id.data.datasets[0].data.push(data.value);
        if (service === 'haproxy') {
            chart_id.data.datasets[1].data.push(data.value1);
            chart_id.data.datasets[2].data.push(data.value2);
        }
        if (is_http) {
            chart_id.data.datasets[3].data.push(data.value3);
        }
        chart_id.update();
    }
}
const serviceChartGenerations = new WeakMap();

function requestServiceChart(canvasId, url, render) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const generation = (serviceChartGenerations.get(canvas) || 0) + 1;
    serviceChartGenerations.set(canvas, generation);
    return $.ajax({
        url,
        type: 'POST',
        data: {time_range: $('#time-range').val()},
        success({chartData}) {
            // A range change or a replacement canvas supersedes an in-flight response.
            if (serviceChartGenerations.get(canvas) !== generation ||
                document.getElementById(canvasId) !== canvas) return;
            render(chartData, canvas);
        }
    });
}

function getHttpChartData(server) {
    if (localStorage.getItem('hide_http_metrics') === 'disabled') return false;
    return requestServiceChart('http_' + server, '/metrics/haproxy/' + server + '/http', data => {
        renderHttpChart([data.http_2xx, data.http_3xx, data.http_4xx, data.http_5xx,
            'HTTP statuses for ' + data.server], data.labels, server);
    });
}
let charts = []
function renderHttpChart(data, labels, server) {
    // Преобразование данных в массивы
    const dataArray0 = data[0].split(',');
    const dataArray1 = data[1].split(',');
    const dataArray2 = data[2].split(',');
    const dataArray3 = data[3].split(',');

    // Удаление последнего пустого элемента в каждом массиве
    dataArray0.pop();
    dataArray1.pop();
    dataArray2.pop();
    dataArray3.pop();

    let ctx = document.getElementById('http_' + server).getContext('2d');
    let myChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: labels.split(','),
            datasets: [
                {
                    normalized: true,
                    label: '2xx',
                    data: dataArray0,
                    borderColor: 'rgba(75, 192, 192, 1)',
                    backgroundColor: 'rgba(75, 192, 192, 0.2)',
                    fill: true
                },
                {
                    normalized: true,
                    label: '3xx',
                    data: dataArray1,
                    borderColor: 'rgba(54, 162, 235, 1)',
                    backgroundColor: 'rgba(54, 162, 235, 0.2)',
                    fill: true
                },
                {
                    normalized: true,
                    label: '4xx',
                    data: dataArray2,
                    borderColor: 'rgba(255, 206, 86, 1)',
                    backgroundColor: 'rgba(255, 206, 86, 0.2)',
                    fill: true
                },
                {
                    normalized: true,
                    label: '5xx',
                    dataArray3,
                    borderColor: 'rgb(255,86,86)',
                    backgroundColor: 'rgba(255,86,86,0.2)',
                    fill: true
                },
            ],
        },
        options: {
			maintainAspectRatio: false,
            scales: {
                y: {
                    beginAtZero: true,
                },
                x: {
                    ticks: {
                        major: {
                            enabled: true,
                            fontStyle: 'bold'
                        },
                        source: 'data',
                        autoSkip: true,
                        autoSkipPadding: 45,
                        maxRotation: 0
                    }
                }
            },
			plugins: {
                title: {
                    display: true,
                    text: data[4],
                    font: {
                        size: 20,
                    },
                },
				legend: {
					display: true,
					labels: {
						color: 'rgb(255, 99, 132)',
						font: {
                            size: 10,
                            family: 'BlinkMacSystemFont'
                        }
					},
                    position: 'bottom'
				}
			}
        }
    });
    charts.push(myChart)
    stream_chart(myChart, 'haproxy', server, 1);
}
function getChartData(server) {
    return requestServiceChart(server, '/metrics/haproxy/' + server, data => {
        renderChart([data.curr_con, data.curr_ssl_con, data.sess_rate, data.server], data.labels, server);
    });
}
function renderChart(data, labels, server) {
    // Преобразование данных в массивы
    const dataArray0 = data[0].split(',');
    const dataArray1 = data[1].split(',');
    const dataArray2 = data[2].split(',');

    // Удаление последнего пустого элемента в каждом массиве
    dataArray0.pop();
    dataArray1.pop();
    dataArray2.pop();
    let ctx = document.getElementById(server);
    let myChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: labels.split(','),
            datasets: [
                {
                    normalized: true,
                    label: 'Connections',
                    data: dataArray0,
                    borderColor: 'rgba(75, 192, 192, 1)',
                    backgroundColor: 'rgba(75, 192, 192, 0.2)',
                    fill: true
                },
                {
                    normalized: true,
                    label: 'SSL Connections',
                    data: dataArray1,
                    borderColor: 'rgba(54, 162, 235, 1)',
                    backgroundColor: 'rgba(54, 162, 235, 0.2)',
                    fill: true
                },
                {
                    normalized: true,
                    label: 'Session rate',
                    data: dataArray2,
                    borderColor: 'rgba(255, 206, 86, 1)',
                    backgroundColor: 'rgba(255, 206, 86, 0.2)',
                    fill: true
                }
            ]
        },
        options: {
			maintainAspectRatio: false,
            scales: {
                y: {
                    beginAtZero: true,
                },
                x: {
                    ticks: {
                        major: {
                            enabled: true,
                            fontStyle: 'bold'
                        },
                        source: 'data',
                        autoSkip: true,
                        autoSkipPadding: 45,
                        maxRotation: 0
                    }
                }
            },
			plugins: {
                title: {
                    display: true,
                    text: data[3],
                    font: {
                        size: 20,
                    },
                },
				legend: {
					display: true,
					labels: {
						color: 'rgb(255, 99, 132)',
						font: {
                            size: 10,
                            family: 'BlinkMacSystemFont'
                        }
					},
                    position: 'bottom'
				}
			}
        }
    });
    charts.push(myChart)
    stream_chart(myChart, 'haproxy', server);
}
function getWafChartData(server) {
    return getServiceChartData('waf', server);
}
function getNginxChartData(server) {
    return getServiceChartData('nginx', server);
}
function getApacheChartData(server) {
    return getServiceChartData('apache', server);
}
function getServiceChartData(service, server) {
    return requestServiceChart(service + '_' + server, '/metrics/' + service + '/' + server, (data, canvas) => {
        const config = return_service_chart_config();
        config.data.labels = data.labels.split(',').filter(Boolean);
        config.data.datasets[0].data = data.curr_con.split(',').filter(Boolean);
        config.options.plugins.title.text = data.server + (service === 'waf' ? ' WAF' : '');
        const chart = new Chart(canvas, config);
        charts.push(chart);
        if (service !== 'waf') stream_chart(chart, service, server);
    });
}
function loadMetrics() {
    let service = $('#service').val();
    $.ajax({
        url: "/metrics/" + service + "/table-metrics",
        beforeSend: function () {
            $('#table_metrics').html('<img class="loading_full_page" src="/static/images/loading.gif"  alt="loading..."/>')
        },
        type: "GET",
        success: function (data) {
            if (data.indexOf('error:') != '-1') {
                toastr.error(data);
            } else {
                $("#table_metrics").html(data);
            }
        }
    });
}
const hostMetricGenerations = {cpu: 0, ram: 0};
function getHostMetricData(metric, ip, field, render) {
    const canvas = document.getElementById(metric);
    if (!canvas) return;
    const generation = ++hostMetricGenerations[metric];
    return $.ajax({
        url: '/metrics/' + metric,
        data: JSON.stringify({ip}),
        contentType: 'application/json',
        type: 'POST',
        success: function (result) {
            // A refresh or a different server may finish before this request.
            if (generation !== hostMetricGenerations[metric] || document.getElementById(metric) !== canvas) return;
            render(result.chartData[field].trim().split(/\s+/).map(value => parseFloat(value)));
        }
    });
}
function getChartDataHapWiRam(ip) {
    return getHostMetricData('ram', ip, 'rams', renderChartHapWiRam);
}
function renderChartHapWiRam(data) {
    const canvas = document.getElementById('ram');
    if (!canvas) return;
    const existing = Chart.getChart(canvas);
    if (existing) {
        existing.data.datasets[0].data = data;
        existing.update();
        return;
    }
    let ctx = canvas.getContext('2d');
    let myChart = new Chart(ctx, {
        type: 'bar',
        data: {
            labels: ['used','free','shared','buff','available','total'],
            datasets: [
                {
                    normalized: true,
                    data: data,
                    backgroundColor: [
                        '#ff6384',
                        '#33ff26',
                        '#ff9f40',
                        '#ffcd56',
                        '#4bc0c0',
                        '#36a2eb',
                    ]
                }
            ]
        },
        options: {
            maintainAspectRatio: false,
            plugins: {
                title: {
                    display: true,
                    text: "RAM usage in Mb",
                    font: {
                        size: 15
                    },
                    padding: {
                        top: 10,
                        bottom: 0
                    }
                },
                legend: {
                    display: false,
                    align: 'start',
                    position: 'left',
                    labels: {
                        color: 'rgb(255, 99, 132)',
                        font: {
                            size: 5,
                            family: 'BlinkMacSystemFont'
                        },
                        boxWidth: 13,
                        padding: 5
                    },
                }
            }
        }
    });
    charts.push(myChart);
}
function getChartDataHapWiCpu(ip) {
    return getHostMetricData('cpu', ip, 'cpus', renderChartHapWiCpu);
}
function renderChartHapWiCpu(data) {
    const canvas = document.getElementById('cpu');
    if (!canvas) return;
    const existing = Chart.getChart(canvas);
    if (existing) {
        existing.data.datasets[0].data = data;
        existing.update();
        return;
    }
    let ctx = canvas.getContext('2d');
    let myChart = new Chart(ctx, {
        type: 'bar',
        data: {
            labels: ['user','sys','nice','idle','wait','hi','si','steal', 'total'],
            datasets: [
                {
                    normalized: true,
                    data: data,
                    backgroundColor: [
						'#ff6384',
						'#36a2eb',
						'#ff9f40',
						'#ffcd56',
						'#4bc0c0',
						'#5d9ceb',
						'#2c6969',
						'#5e1313',
					]
                }
            ]
        },
        options: {
            animation: true,
			maintainAspectRatio: false,
			plugins: {
				title: {
					display: true,
					text: "CPU usage in %",
					font: { size: 15 },
					padding: { top: 10 }
				},
				legend: {
					display: false,
					position: 'left',
					align: 'end',
					labels: {
						color: 'rgb(255, 99, 132)',
						font: { size: 10, family: 'BlinkMacSystemFont' },
						boxWidth: 13,
						padding: 5
					},
				}
			},
            scales: {
                x: {
                    ticks: {
                        max: 100,
                        min: 100
                    }
                }
            },
        }
    });
    charts.push(myChart);
}
$( function() {
   $('#dis_table_metric').click(function() {
       localStorage.setItem('table_metrics', 0);
       $('#body_table_metrics').css('display', 'none');
       $('#en_table_metric').css('display', 'inline');
       $('#dis_table_metric').css('display', 'none');
   });
    $('#en_table_metric').click(function() {
        localStorage.setItem('table_metrics', 1);
        $('#en_table_metric').css('display', 'none');
        $('#dis_table_metric').css('display', 'inline');
        loadMetrics();
    });

    // Check is showing http metrics enabled
    let hide_http_metrics = localStorage.getItem('hide_http_metrics');
    if(hide_http_metrics === null) {
        $('#hide_http_metrics').prop('checked', false);
        $('#hide_http_metrics').checkboxradio('refresh');
        $('.http_metrics_div').show();
    } else if (hide_http_metrics === 'disabled') {
        $('#hide_http_metrics').prop('checked', true);
        $('#hide_http_metrics').checkboxradio('refresh');
        $('.http_metrics_div').hide();
    }
    // Disable or enable showing http metrics
    $('#hide_http_metrics').change(function() {
        if($(this).is(':checked')) {
            localStorage.setItem('hide_http_metrics', 'disabled');
            $('.http_metrics_div').hide();
            showMetrics();
        } else {
            localStorage.removeItem('hide_http_metrics');
            $('.http_metrics_div').show();
            showMetrics();
        }
    });
});
function showOverviewHapWI() {
	getChartDataHapWiCpu('127.0.0.1');
	getChartDataHapWiRam('127.0.0.1');
	NProgress.configure({showSpinner: false});
}
function updatingCpuRamCharts() {
	if (cur_url[0] == 'overview') {
		showOverviewHapWI();
	} else if (cur_url[0] == 'service' && cur_url[2]) {
		NProgress.configure({showSpinner: false});
        showOverviewHapWI();
	} else {
        removeData();
    }
}
