# Health Van Planner UI on nginx, for Cloud Run.
#   gcloud run deploy health-van-ui --source . --region us-east1 --allow-unauthenticated \
#     --set-env-vars MAPS_API_KEY=AIza...,AGENT_URL=https://clinic-planner-214780842367.us-east1.run.app
FROM nginx:1.27-alpine
ENV AGENT_URL=https://clinic-planner-214780842367.us-east1.run.app
ENV NGINX_ENVSUBST_FILTER=AGENT_URL
COPY default.conf.template /etc/nginx/templates/default.conf.template
COPY 40-write-config.sh /docker-entrypoint.d/40-write-config.sh
COPY index.html app.js pdf.js styles.css config.js favicon.svg mock_plan.json /usr/share/nginx/html/
COPY counties/ /usr/share/nginx/html/counties/
RUN chmod +x /docker-entrypoint.d/40-write-config.sh && rm -f /etc/nginx/conf.d/default.conf
EXPOSE 8080
