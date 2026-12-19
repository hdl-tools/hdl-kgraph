// #225: reset-domain crossings. Each rd_* module is its own top with its own
// two clocks; a register in clk_a generates a reset used in clk_b.

// A 2-flop reset synchronizer: async assert, de-assert synchronized to clk.
// The output goes through a scan-reset mux whose select is a primary input.
module rd_rst_sync (input logic clk, input logic rst_ni, input logic scan_i,
                    input logic scan_rst_ni, output logic rst_no);
  logic q1, q2;
  always_ff @(posedge clk or negedge rst_ni)
    if (!rst_ni) begin q1 <= 1'b0; q2 <= 1'b0; end
    else begin q1 <= 1'b1; q2 <= q1; end
  assign rst_no = scan_i ? scan_rst_ni : q2;
endmodule

// Generated in clk_a, synchronized into clk_b and used there: no crossing.
module rd_synced (input logic clk_a, input logic clk_b, input logic d, input logic scan,
                  input logic srst, output logic q);
  logic soft_rst_q, rst_b_n;
  always_ff @(posedge clk_a) soft_rst_q <= d;
  rd_rst_sync u_sync (.clk(clk_b), .rst_ni(soft_rst_q), .scan_i(scan),
                      .scan_rst_ni(srst), .rst_no(rst_b_n));
  always_ff @(posedge clk_b or negedge rst_b_n) if (!rst_b_n) q <= 1'b0; else q <= d;
endmodule

// The same reset used raw in clk_b too: reported (no_synchronizer), once,
// for the raw flop only.
module rd_raw (input logic clk_a, input logic clk_b, input logic d, input logic scan,
               input logic srst, output logic q, output logic r);
  logic soft_rst_q, rst_b_n;
  always_ff @(posedge clk_a) soft_rst_q <= d;
  rd_rst_sync u_sync (.clk(clk_b), .rst_ni(soft_rst_q), .scan_i(scan),
                      .scan_rst_ni(srst), .rst_no(rst_b_n));
  always_ff @(posedge clk_b or negedge rst_b_n) if (!rst_b_n) q <= 1'b0; else q <= d;
  always_ff @(posedge clk_b or negedge soft_rst_q) if (!soft_rst_q) r <= 1'b0; else r <= d;
endmodule

// Three processes of logic between the clk_a register and the clk_b flops
// (a PLL-lock-style AND, a scan mux, an inverter): reported at depth 3.
module rd_deep (input logic clk_a, input logic clk_b, input logic por_n, input logic d,
                input logic scan, input logic srst, output logic q, output logic c);
  logic lock_q, rst_and, rst_mux, rst_n;
  logic [3:0] cnt;
  always_ff @(posedge clk_a) lock_q <= d;
  assign rst_and = por_n & lock_q;
  assign rst_mux = scan ? srst : rst_and;
  always_comb rst_n = ~(~rst_mux);
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 1'b0; else q <= d;
  // A counter is no synchronizer, whatever resets it.
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) cnt <= '0; else cnt <= cnt + 1;
  assign c = cnt[3];
endmodule

// Synchronized into clk_b, then ANDed with a raw clk_a register: logic after
// the synchronizer.
module rd_after_sync (input logic clk_a, input logic clk_b, input logic por_n, input logic d,
                      output logic q);
  logic soft_rst_q, rst_b_n, rst_and_n;
  logic [1:0] sync_q;
  always_ff @(posedge clk_a) soft_rst_q <= d;
  always_ff @(posedge clk_b or negedge por_n)
    if (!por_n) sync_q <= 2'b00; else sync_q <= {sync_q[0], 1'b1};
  assign rst_b_n = sync_q[1];
  assign rst_and_n = rst_b_n & soft_rst_q;
  always_ff @(posedge clk_b or negedge rst_and_n) if (!rst_and_n) q <= 1'b0; else q <= d;
endmodule

// Synchronized, but into clk_a, and used in clk_b.
module rd_wrong_domain (input logic clk_a, input logic clk_b, input logic por_n, input logic d,
                        output logic q);
  logic [1:0] sync_q;
  logic rst_a_n;
  always_ff @(posedge clk_a or negedge por_n)
    if (!por_n) sync_q <= 2'b00; else sync_q <= {sync_q[0], 1'b1};
  assign rst_a_n = sync_q[1];
  always_ff @(posedge clk_b or negedge rst_a_n) if (!rst_a_n) q <= 1'b0; else q <= d;
endmodule

// An inline shift-register synchronizer in clk_b for a clk_a reset, and a
// single flop (one stage) that is not one.
module rd_inline (input logic clk_a, input logic clk_b, input logic d, output logic q,
                  output logic r);
  logic soft_rst_q, one_q;
  logic [1:0] sync_q;
  always_ff @(posedge clk_a) soft_rst_q <= d;
  always_ff @(posedge clk_b or negedge soft_rst_q)
    if (!soft_rst_q) sync_q <= 2'b00; else sync_q <= {sync_q[0], 1'b1};
  always_ff @(posedge clk_b or negedge sync_q[1]) if (!sync_q[1]) q <= 1'b0; else q <= d;
  always_ff @(posedge clk_b or negedge soft_rst_q) if (!soft_rst_q) one_q <= 1'b0; else one_q <= 1'b1;
  always_ff @(posedge clk_b or negedge one_q) if (!one_q) r <= 1'b0; else r <= d;
endmodule

// One clk_a reset synchronized into two other domains by two instances of
// one synchronizer (analysed per instance path, #180) and used in each: no
// crossing; a third flop uses clk_b's synchronized reset in clk_c.
module rd_two_inst (input logic clk_a, input logic clk_b, input logic clk_c, input logic d,
                    input logic scan, input logic srst, output logic qb, output logic qc,
                    output logic x);
  logic soft_rst_q, rst_b_n, rst_c_n;
  always_ff @(posedge clk_a) soft_rst_q <= d;
  rd_rst_sync u_b (.clk(clk_b), .rst_ni(soft_rst_q), .scan_i(scan), .scan_rst_ni(srst),
                   .rst_no(rst_b_n));
  rd_rst_sync u_c (.clk(clk_c), .rst_ni(soft_rst_q), .scan_i(scan), .scan_rst_ni(srst),
                   .rst_no(rst_c_n));
  always_ff @(posedge clk_b or negedge rst_b_n) if (!rst_b_n) qb <= 1'b0; else qb <= d;
  always_ff @(posedge clk_c or negedge rst_c_n) if (!rst_c_n) qc <= 1'b0; else qc <= d;
  always_ff @(posedge clk_c or negedge rst_b_n) if (!rst_b_n) x <= 1'b0; else x <= d;
endmodule
