import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import type { ForecastBucket } from '../../types/api';
import { money, moneyCompact } from '../../lib/format';

export function ForecastChart({ buckets }: { buckets: ForecastBucket[] }) {
  return (
    <div className="h-[132px] w-full">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={buckets} margin={{ top: 6, right: 4, left: 0, bottom: 0 }} barGap={2} barCategoryGap="22%">
          <CartesianGrid vertical={false} stroke="#E2E6EC" />
          <XAxis
            dataKey="label"
            tick={{ fill: '#667085', fontSize: 10 }}
            axisLine={{ stroke: '#C8D0DA' }}
            tickLine={false}
            interval={0}
          />
          <YAxis
            tickFormatter={(v: number) => moneyCompact(v)}
            tick={{ fill: '#667085', fontSize: 10 }}
            axisLine={false}
            tickLine={false}
            width={46}
          />
          <Tooltip
            cursor={{ fill: 'rgba(16,27,45,0.04)' }}
            formatter={(value) => money(Number(value))}
            contentStyle={{
              background: '#FFFFFF',
              border: '1px solid #C8D0DA',
              borderRadius: 6,
              boxShadow: '0 8px 24px rgba(16, 27, 45, 0.12)',
              fontSize: 11,
              color: '#101B2D',
            }}
            labelStyle={{ color: '#475467', marginBottom: 2 }}
            itemStyle={{ padding: 0 }}
          />
          <Legend
            iconType="square"
            iconSize={8}
            wrapperStyle={{ fontSize: 10, color: '#475467', paddingTop: 2 }}
            height={16}
          />
          <Bar dataKey="amount_cents" name="Expected" fill="#C8D0DA" radius={[2, 2, 0, 0]} animationDuration={500} />
          <Bar dataKey="weighted_cents" name="Probability-weighted" fill="#2E4AA8" radius={[2, 2, 0, 0]} animationDuration={500} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
