// #212: an async reset whose name has a domain word between `rst` and the
// polarity suffix. Read as a clock, it made both processes multi-clock, so
// the a_q crossing (clk_a -> clk_b) was skipped while the report said
// "complete".
module rst_domain_word (
    input  logic clk_a,
    input  logic clk_b,
    input  logic rst_tck_n,
    input  logic d,
    output logic q
);
  logic a_q;
  always_ff @(posedge clk_a or negedge rst_tck_n) if (!rst_tck_n) a_q <= 1'b0; else a_q <= d;
  always_ff @(posedge clk_b or negedge rst_tck_n) if (!rst_tck_n) q <= 1'b0; else q <= a_q;
endmodule

// No reset-like name at all: the if-template alone says which edge terms are
// the async reset/set (tested by the outermost if / else-if chain) and which
// is the clock (never tested).
module rst_by_structure (
    input  logic clk_a,
    input  logic clk_b,
    input  logic init_q,
    input  logic set_q,
    input  logic d,
    output logic q
);
  logic a_q;
  always_ff @(posedge clk_a or negedge init_q) begin
    if (init_q == 1'b0) a_q <= 1'b0;
    else a_q <= d;
  end
  always @(posedge clk_b or negedge init_q or posedge set_q)
    if (~init_q) q <= 1'b0;
    else if (set_q) q <= 1'b1;
    else q <= a_q;
endmodule
