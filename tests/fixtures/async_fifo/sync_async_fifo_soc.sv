// #218: the SoC's gray FIFO shape (cdc_gray_fifo). Binary pointer registers
// index the memory; the gray code is computed in the next-state logic and
// registered next to them; each pointer crosses through one afifo_sync
// instance (sync_async_fifo_sync.sv); the flags are registered. The wrapper
// uses the FIFO both ways on two clocks (per-instance copies) and its reader
// uses the data in logic. The read data (reported on `fwd_data` and
// `rev_data`) is `async_fifo` in both instances; the pointers stay `gray`.
module afifo_soc_fifo #(parameter int W = 8, parameter int DEPTH = 4) (
    input  logic         wr_clk_i,
    input  logic         wr_rst_n_i,
    input  logic [W-1:0] wr_data_i,
    input  logic         wr_valid_i,
    output logic         wr_ready_o,
    input  logic         rd_clk_i,
    input  logic         rd_rst_n_i,
    output logic [W-1:0] rd_data_o,
    output logic         rd_valid_o,
    input  logic         rd_ready_i
);
  localparam int PTR_W = $clog2(DEPTH) + 1;
  localparam int ADDR_W = PTR_W - 1;
  logic [PTR_W-1:0] wr_bin_q, wr_bin_d, wr_gray_q, wr_gray_d;
  logic [PTR_W-1:0] rd_bin_q, rd_bin_d, rd_gray_q, rd_gray_d;
  logic [PTR_W-1:0] wr_gray_sync_r, rd_gray_sync_w;
  logic wr_en, rd_en, empty_q, full_q;

  assign wr_en     = wr_valid_i && wr_ready_o;
  assign wr_bin_d  = wr_bin_q + PTR_W'(wr_en);
  assign wr_gray_d = (wr_bin_d >> 1) ^ wr_bin_d;
  always_ff @(posedge wr_clk_i or negedge wr_rst_n_i)
    if (!wr_rst_n_i) begin wr_bin_q <= '0; wr_gray_q <= '0; end
    else begin wr_bin_q <= wr_bin_d; wr_gray_q <= wr_gray_d; end

  assign rd_en     = rd_valid_o && rd_ready_i;
  assign rd_bin_d  = rd_bin_q + PTR_W'(rd_en);
  assign rd_gray_d = (rd_bin_d >> 1) ^ rd_bin_d;
  always_ff @(posedge rd_clk_i or negedge rd_rst_n_i)
    if (!rd_rst_n_i) begin rd_bin_q <= '0; rd_gray_q <= '0; end
    else begin rd_bin_q <= rd_bin_d; rd_gray_q <= rd_gray_d; end

  afifo_sync #(.W(PTR_W)) u_wr_ptr_to_rd (
      .clk_i(rd_clk_i), .rst_n_i(rd_rst_n_i), .d_i(wr_gray_q), .q_o(wr_gray_sync_r));
  afifo_sync #(.W(PTR_W)) u_rd_ptr_to_wr (
      .clk_i(wr_clk_i), .rst_n_i(wr_rst_n_i), .d_i(rd_gray_q), .q_o(rd_gray_sync_w));

  always_ff @(posedge rd_clk_i or negedge rd_rst_n_i)
    if (!rd_rst_n_i) empty_q <= 1'b1;
    else empty_q <= (rd_gray_d == wr_gray_sync_r);
  always_ff @(posedge wr_clk_i or negedge wr_rst_n_i)
    if (!wr_rst_n_i) full_q <= 1'b0;
    else full_q <= (wr_gray_d == {~rd_gray_sync_w[PTR_W-1:PTR_W-2], rd_gray_sync_w[PTR_W-3:0]});
  assign rd_valid_o = !empty_q;
  assign wr_ready_o = wr_rst_n_i && !full_q;

  logic [W-1:0] mem_q [DEPTH];
  always_ff @(posedge wr_clk_i) if (wr_en) mem_q[wr_bin_q[ADDR_W-1:0]] <= wr_data_i;
  assign rd_data_o = mem_q[rd_bin_q[ADDR_W-1:0]];
endmodule

module afifo_soc_top (
    input  logic       a_clk,
    input  logic       a_rst_n,
    input  logic       b_clk,
    input  logic       b_rst_n,
    input  logic [7:0] a_data,
    input  logic       a_valid,
    output logic [7:0] a_sum_q,
    output logic [7:0] b_sum_q
);
  logic [7:0] fwd_data, rev_data;
  logic fwd_valid, rev_valid, fwd_ready, rev_ready;
  afifo_soc_fifo u_fwd (
      .wr_clk_i(a_clk), .wr_rst_n_i(a_rst_n), .wr_data_i(a_data), .wr_valid_i(a_valid),
      .wr_ready_o(fwd_ready), .rd_clk_i(b_clk), .rd_rst_n_i(b_rst_n), .rd_data_o(fwd_data),
      .rd_valid_o(fwd_valid), .rd_ready_i(1'b1));
  afifo_soc_fifo u_rev (
      .wr_clk_i(b_clk), .wr_rst_n_i(b_rst_n), .wr_data_i(b_sum_q), .wr_valid_i(fwd_valid),
      .wr_ready_o(rev_ready), .rd_clk_i(a_clk), .rd_rst_n_i(a_rst_n), .rd_data_o(rev_data),
      .rd_valid_o(rev_valid), .rd_ready_i(1'b1));
  // The readers use the data in logic.
  always_ff @(posedge b_clk) if (fwd_valid) b_sum_q <= b_sum_q + fwd_data;
  always_ff @(posedge a_clk) if (rev_valid) a_sum_q <= a_sum_q ^ rev_data;
endmodule
