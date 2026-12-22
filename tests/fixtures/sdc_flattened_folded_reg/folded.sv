// #373.2: register folded into its instance's flattened name
// (u_top_u_sync_q_reg, gen_blk_0__u_sync_q_reg, u_arr_0__q_reg, u_x_y_z_q_reg).
module msync(input logic clk, input logic d, input logic [1:0] dv,
             output logic q, output logic [1:0] qv);
  always_ff @(posedge clk) q <= d;
  always_ff @(posedge clk) qv <= dv;
endmodule

module gsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module sync(input logic clk, input logic d, output logic q, output logic qs);
  always_ff @(posedge clk) q <= d;
  always_ff @(posedge clk) qs <= d;
endmodule

module isync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module hsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module csync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module dsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module mid(input logic clk, input logic d, input logic [1:0] dv,
           output logic q, output logic [1:0] qv);
  msync u_sync(.clk(clk), .d(d), .dv(dv), .q(q), .qv(qv));
endmodule

module gmid(input logic clk, input logic d, output logic q);
  if (1) begin : g_on
    hsync u_h(.clk(clk), .d(d), .q(q));
  end
endmodule

module xa(input logic clk, input logic d, output logic q);
  csync y_z(.clk(clk), .d(d), .q(q));
endmodule

module xb(input logic clk, input logic d, output logic q);
  dsync z(.clk(clk), .d(d), .q(q));
endmodule

module top(
  input logic clk_a, input logic clk_b, input logic d,
  output logic q1, output logic [1:0] qv1,
  output logic [1:0] qg, output logic [1:0] qa, output logic qs,
  output logic qi, output logic qh, output logic qx, output logic qy,
  output logic u_top_u_sync_r
);
  logic a1, ai, ah, ax, ay, ar;
  logic [1:0] av, ag, aa;
  always_ff @(posedge clk_a) begin
    a1 <= d;
    av <= {d, !d};
    ag <= {a1, !d};
    aa <= {d, a1};
    ai <= a1 ^ d;
    ah <= a1 ^ !d;
    ax <= !a1;
    ay <= a1 | d;
    ar <= a1 & d;
  end
  // Real top-level flop whose name looks like a folded register (wins over fold).
  always_ff @(posedge clk_b) u_top_u_sync_r <= ar;

  mid u_top(.clk(clk_b), .d(a1), .dv(av), .q(q1), .qv(qv1));
  for (genvar i = 0; i < 2; i++) begin : gen_blk
    gsync u_sync(.clk(clk_b), .d(ag[i]), .q(qg[i]));
  end
  sync u_arr[1:0](.clk(clk_b), .d(aa), .q(qa), .qs(qs));
  if (1) begin : gen_if
    isync u_gi(.clk(clk_b), .d(ai), .q(qi));
  end
  gmid u_g(.clk(clk_b), .d(ah), .q(qh));
  xa u_x(.clk(clk_b), .d(ax), .q(qx));
  xb u_x_y(.clk(clk_b), .d(ay), .q(qy));
endmodule
