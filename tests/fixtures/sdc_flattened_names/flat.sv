// #351: set_false_path get_cells objects naming an instance by the flattened
// name a synthesis flow writes (gen_blk_0__u_sync, u_top_u_sync, u_arr_1_),
// alone or as the instance part of a register name (gen_blk_0__u_sync/q_reg).
// Every capturing flop is on clk_b and reads a clk_a flop; each sits in its
// own module so the tests can tell the crossings apart.
//   u_top (mid)        holds u_sync (msync)
//   u_arr[1:0] (sync)  an instance array
//   gen_blk[0..1]      a generate loop of gsync u_sync
//   gen_if             an if-generate block holding isync u_gi
//   u_x (xa)           holds csync y_z;  u_x_y (xb) holds dsync z, so the
//                      flattened u_x_y_z reads two ways
//   u_p (pmid)         holds psync u_q;  the top also has rsync u_p_u_q, a
//                      real instance with the flattened name of u_p/u_q
//   u_g (gmid)         holds the if-generate block g_on with hsync u_h
module sync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module msync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module gsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module isync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module csync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module dsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module psync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module rsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module hsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module gmid(input logic clk, input logic d, output logic q);
  if (1) begin : g_on
    hsync u_h(.clk(clk), .d(d), .q(q));
  end
endmodule

module mid(input logic clk, input logic d, output logic q);
  msync u_sync(.clk(clk), .d(d), .q(q));
endmodule

module xa(input logic clk, input logic d, output logic q);
  csync y_z(.clk(clk), .d(d), .q(q));
endmodule

module xb(input logic clk, input logic d, output logic q);
  dsync z(.clk(clk), .d(d), .q(q));
endmodule

module pmid(input logic clk, input logic d, output logic q);
  psync u_q(.clk(clk), .d(d), .q(q));
endmodule

module top(input logic clk_a, input logic clk_b, input logic d,
           output logic q1, output logic [1:0] qa, output logic [1:0] qg,
           output logic qi, output logic qx, output logic qy,
           output logic qp, output logic qr, output logic qh);
  logic a1, ai, ax, ay, ap, ar, ah;
  logic [1:0] aa, ag;
  always_ff @(posedge clk_a) begin
    a1 <= d;
    aa <= {d, a1};
    ag <= {a1, !d};
    ai <= a1 ^ d;
    ax <= !a1;
    ay <= a1 | d;
    ap <= a1 & d;
    ar <= !(a1 & d);
    ah <= a1 ^ !d;
  end
  mid u_top(.clk(clk_b), .d(a1), .q(q1));
  sync u_arr[1:0](.clk(clk_b), .d(aa), .q(qa));
  for (genvar i = 0; i < 2; i++) begin : gen_blk
    gsync u_sync(.clk(clk_b), .d(ag[i]), .q(qg[i]));
  end
  if (1) begin : gen_if
    isync u_gi(.clk(clk_b), .d(ai), .q(qi));
  end
  xa u_x(.clk(clk_b), .d(ax), .q(qx));
  xb u_x_y(.clk(clk_b), .d(ay), .q(qy));
  pmid u_p(.clk(clk_b), .d(ap), .q(qp));
  rsync u_p_u_q(.clk(clk_b), .d(ar), .q(qr));
  gmid u_g(.clk(clk_b), .d(ah), .q(qh));
endmodule
